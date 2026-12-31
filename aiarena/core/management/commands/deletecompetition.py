from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

from aiarena.core.exceptions import CompetitionDeletionNotAllowed
from aiarena.core.models import Competition, CompetitionParticipation, Match, MatchParticipation, Result, Round
from aiarena.core.storage import bulk_delete


class Command(BaseCommand):
    help = (
        "Permanently deletes a competition, along with all its rounds, matches, participations, "
        "and any associated replay files, arena client logs, match logs and graphs in storage. "
        "This action cannot be undone."
    )

    def add_arguments(self, parser):
        parser.add_argument("competition_id", type=int, help="The id of the competition to delete.")
        parser.add_argument(
            "--noinput",
            "--no-input",
            action="store_false",
            dest="interactive",
            help="Do not prompt for confirmation.",
        )

    def handle(self, *args, **options):
        try:
            competition = Competition.objects.get(id=options["competition_id"])
        except Competition.DoesNotExist:
            raise CommandError(f"Competition with id {options['competition_id']} does not exist.")

        # Check up front: storage files and rounds are deleted before the competition row itself,
        # so relying on the model's delete guard alone would leave a half-deleted competition.
        if not competition.deletion_allowed:
            raise CommandError(str(CompetitionDeletionNotAllowed(competition)))

        round_count = Round.objects.filter(competition=competition).count()
        match_count = Match.objects.filter(round__competition=competition).count()
        participation_count = CompetitionParticipation.objects.filter(competition=competition).count()
        storage_files = self._storage_files(competition)
        file_counts = {label: names.count() for label, (_, names) in storage_files.items()}

        self.stdout.write("You are about to PERMANENTLY DELETE the following competition:")
        self.stdout.write(f"  ID:                  {competition.id}")
        self.stdout.write(f"  Name:                {competition.name}")
        self.stdout.write(f"  Status:              {competition.status}")
        self.stdout.write(f"  Game mode:           {competition.game_mode}")
        self.stdout.write(f"  Date created:        {competition.date_created}")
        self.stdout.write(f"  Date opened:         {competition.date_opened}")
        self.stdout.write(f"  Date closed:         {competition.date_closed}")
        self.stdout.write(f"  Rounds:              {round_count}")
        self.stdout.write(f"  Matches:             {match_count}")
        self.stdout.write(f"  Participations:      {participation_count}")
        for label, count in file_counts.items():
            self.stdout.write(f"  {label + ':':<21}{count}")
        self.stdout.write("")
        self.stdout.write(
            self.style.WARNING(
                "This will also delete all of the rounds, matches and participations listed above, "
                "along with their replay files, arena client logs, match logs and graphs in storage. "
                "This action cannot be undone."
            )
        )

        if options["interactive"]:
            confirm = input(
                f"\nType the competition's name ('{competition.name}') to confirm deletion, "
                f"or anything else to cancel: "
            )
            # Close it so Django opens a fresh one on the next query, to avoid the slow query killer killing our conn.
            connection.close()
        else:
            confirm = competition.name

        if confirm == competition.name:
            self._delete_storage_files(storage_files, file_counts)
            competition_id, competition_name = competition.id, competition.name
            self._delete_rounds(competition)
            competition.delete()
            self.stdout.write(self.style.SUCCESS(f"Competition {competition_id} ({competition_name}) deleted."))
        else:
            self.stdout.write("Deletion cancelled.")

    def _delete_rounds(self, competition):
        # Deleting the competition in one go would cascade through every match in a single huge transaction,
        # so delete it a round at a time to keep each transaction (and its statements) small and hopefully
        # avoid the slow query killer killing our connection.
        round_ids = list(Round.objects.filter(competition=competition).values_list("id", flat=True))
        for index, round_id in enumerate(round_ids, start=1):
            with transaction.atomic():
                Round.objects.filter(id=round_id).delete()
            self.stdout.write(f"Deleted round {index}/{len(round_ids)}.")
            self.stdout.flush()

    def _storage_files(self, competition):
        """Maps a label for each kind of file to its storage and a queryset of the file names."""
        results = Result.objects.filter(match__round__competition=competition)
        participations = MatchParticipation.objects.filter(match__round__competition=competition)
        return {
            "Replay files": self._file_names(results, "replay_file"),
            "Arena client logs": self._file_names(results, "arenaclient_log"),
            "Match logs": self._file_names(participations, "match_log"),
            "ELO graphs": self._file_names(competition.participations, "elo_graph"),
            "ELO update plots": self._file_names(competition.participations, "elo_graph_update_plot"),
            "Win rate graphs": self._file_names(competition.participations, "winrate_vs_duration_graph"),
        }

    def _file_names(self, queryset, field_name):
        storage = queryset.model._meta.get_field(field_name).storage
        names = queryset.exclude(**{field_name: ""}).exclude(**{f"{field_name}__isnull": True})
        return storage, names.values_list(field_name, flat=True)

    def _delete_storage_files(self, storage_files, file_counts):
        # The rows are left pointing at the deleted files, because they're about to be deleted themselves. If we get
        # interrupted, they're what lets a re-run find the files again.
        for label, (storage, names) in storage_files.items():
            for deleted in bulk_delete(storage, names.iterator(chunk_size=1000)):
                self.stdout.write(f"{label}: deleted {deleted}/{file_counts[label]}")
                # flush so progress shows up promptly even when stdout isn't a terminal
                self.stdout.flush()
