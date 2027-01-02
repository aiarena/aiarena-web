# Matchmaking

Deciding which bots of a competition play each other, together with the round lifecycle and the
division assignment that this relies on. Requested matches are not matchmaking: they are dispatched
elsewhere and always go first.

## A matchmaker creates matches; starting them is not its job

A matchmaker decides who plays whom and creates the matches, unstarted. Its caller starts them, so a
matchmaker never starts a match itself.

A matchmaker may schedule matches ahead of time, as unstarted matches of an open round. Choosing which
of them goes next happens outside this package too, and before the matchmaker is asked for anything.
So that code must not depend on any one matchmaker: a schedule has to be played out even if the
competition has since moved on to a matchmaker that didn't create it.

Having a schedule is a matchmaker's choice, not something every matchmaker goes through. One that
picks a pair only when an arena client asks returns that one match, and the caller starts it in the
same transaction or rolls it back: left waiting, the pairing would go stale.

The oldest open round is played first. Within a round, matches between bots with bot data go first,
since those bots can play only one match at a time, then matches whose bots have waited longest. Only
the last few hours count for that, to keep the lookup cheap: bots idle for longer rank like bots that
have never played.

## Every ladder match belongs to a round

Results, ELO, statistics, trends, the cross-competition priority order and closing a competition all
find a competition's matches through their round, and a match without a round is treated as a
requested match: it is never rated. So a matchmaker must never create a ladder match outside a
round. It is also why a new way of picking matches should plug into rounds rather than route around
them: everything keyed on rounds then keeps working unchanged.

## Opening a round is shared, and it is where divisions change

Opening a round advances the competition's cycle and, at the start of a cycle, re-ranks the
participants into divisions; it also records who took part in the most recent round, which the final
standings of a closed competition are read from. Every matchmaker opens rounds through that one path,
so divisions and the cycle mean the same thing whichever matchmaker runs. Don't create rounds
directly.

Every bot that plays in a round has a division and is marked as taking part in it; the final standings
leave out any other. Round-robin gets this for free, as it schedules only bots that have a division when
the round opens. A matchmaker that lets bots into an open round must see to it when it picks them: a bot
without a division goes to the bottom one until the next division update ranks it.

Results keep arriving while a round opens, and both write to the same participants. Submitting a
result must save only the rating and statistics it changed: saving the whole row would put back the
division and the most-recent-round mark as they were before the round opened. The same goes for
recalculating statistics, which reads its participants long before it saves them, and for opening a
round, which must save only the cycle and the number of divisions: an admin can edit the competition
while a request holds its copy, and a pause or a matchmaker switch made meanwhile must survive.

## Two matchmakers, chosen per competition

Each competition picks round-robin or stochastic, and can switch either way at any time; switching
back is the rollback. A request first starts any unstarted match of an open round, and only then asks
the competition's matchmaker. That one order makes switching safe without a switch action: after a
switch to stochastic, round-robin's leftovers are played out while stochastic fills the slots they
can't use; after a switch back, round-robin simply continues. Nothing about results, ratings or
statistics depends on which matchmaker picked a match; a round records it only for display and for
telling the two apart afterwards.

## Round-robin

A round's whole schedule, every pair within a division once, is created when the round opens. A new
round is generated only when nothing in the open rounds can start and the competition is below its
limit of active rounds.

## Stochastic: rounds become periods

The stochastic matchmaker has no schedule. Each request scores every pair of free bots on skill,
fairness and opponent variety, samples one and creates its match, which is started before the request
ends. Its rounds are periods, a UTC day each: the day's first match opens one. Divisions keep updating
when a round opens, so they keep meaning standing, but they play no part in who meets whom.

A period accepts new matches until it is sealed, and only a sealed round can complete; otherwise a
period would complete whenever its running matches happened to run out. Sealing happens whenever any
round opens, when the competition starts closing (or it would never close), and on every request of a
competition that isn't stochastic (after a switch back, an open period would otherwise never complete
and would count as an active round). Sealing a round with nothing running completes it straight
away, so seal through the helper that does both. Closing starts from more than one place, as an admin
can also set the status by hand; each of them has to seal.

A day has one period. If the competition leaves stochastic and returns within the day, the day's
sealed period is reopened, completed or not, rather than a second one opened: a second would count as
another round of the division cycle.

A period never holds an unstarted match: a picked match that fails to start is rolled back, and so
is the period if it was opened for that match. The first step of every request, starting unstarted
matches of open rounds, relies on that to find only round-robin's leftovers.

Every bot plays one match of a stochastic competition at a time, bots without bot data included,
although the ladder would let those play several. On a small ladder, as when a competition opens,
they would otherwise take every spare server and play several times as often as bots with bot data.
On a full ladder few bots are busy, so the rule costs nothing.

That rule is per competition. A bot without bot data may be playing in another competition, or a
requested match, at the same time, as it always could; counting those would let a round-robin
competition, which starts such a bot's matches side by side, keep it out of the stochastic one. A
bot with bot data is busy while any match anywhere holds its data, as the start check says. How much
a bot has played, and against whom, is counted only within the competition.

Finding a competition's recent matches by start time alone is a trap: matches reach their
competition only through their round, so the database walks back through every competition's matches
until it has enough, which for a new competition is all of them. Go through the competition's rounds,
bounded in time.

## The scoring mirrors the prototype

The parameters were tuned by simulation in the matchmaking prototype, so the scoring core is a pure
port of its functions and is tested against snapshots exported from it. Changing how pairs are scored
means changing the prototype too, re-tuning there, and exporting the snapshots again; the competition's
parameters only make sense for the scoring they were tuned with.

What the scores are computed from is the other half. The prototype keeps books as it dispatches;
here every request rebuilds them from the database: ranks, games in the fairness window, who is
free, and the games since two bots last met. That is tested by replaying match histories the
prototype dispatched and comparing what each side then knows, and which pair it would pick.

## Starting a match has one authority

Whether a match may start (a bot with bot data already busy, a bot whose files only a trusted arena
client may download) is decided by the match starter's checks at the moment of starting, under a
lock. Code that filters candidates earlier must use the same rules, not re-derive them; the bot-level
trusted-client rule and the list of a bot's running matches exist so that it can. The start-time
check stays the final word, because another competition can take a bot in between.

The start check locks only the match, so two competitions starting matches for one bot at the same
instant can both pass it. The stochastic matchmaker therefore locks both bots, always in the same
order, and looks again whether they are free before it creates their match; the locks last until the
match has started, which keeps stochastic competitions apart. Round-robin's scheduled matches are
started without locking the bots, as they always have been.

## One request at a time per competition, under the matchmaking lock

The coordinator calls into matchmaking inside a transaction, one per competition, and first takes
that competition's matchmaking lock and reads the competition afresh. So requests for one competition
take turns, and each sees what the one before it wrote: its match as running, the period it opened.
Starting to close a competition takes the lock too, because it seals. Anything else that seals or
reopens a period, or decides from which bots are free, must hold it.

A competition that has no match to start is rolled back before the next one is tried. That is what
releases its lock: a GraphQL mutation runs in a transaction of its own, inside which the coordinator's
is only a savepoint, and leaving a savepoint normally keeps its locks. Holding one competition's lock
while waiting for another's could deadlock with a request that tries them in another order.

The lock is its own thing, not the competition's row. Completing a round locks that row, to try
closing the competition, from inside a result submission that already holds the rows of its bots; a
request that held the competition's row while waiting for one of those bots would deadlock with it.

The order is: the matchmaking lock, then bots, then matches, then the competition's row. Whoever takes
several of them keeps to it:
- The admin form saves the competition, which locks its row, and may then close it, so it takes the
  matchmaking lock before it reads the competition.
- A result submission saves its bots, then its match, and completes the round last. So a request that
  seals and goes on to schedule a round, which locks every bot, first locks the bots playing in the
  period.
- Sealing leaves the competition's row alone unless the competition is closing.

Result submissions don't take the lock, so sealing and the last result of a period can cross: each
would see the other as not yet done, and the round would never complete. Sealing therefore waits for
results being written to the round's matches, and a completion check reads the round afresh. Keep
both if either is touched.

## "Can't play now" rolls back

The expected "can't play now" exceptions (no maps, paused or closing, not enough bots, too many
active rounds) end the attempt at that competition, and the coordinator rolls back whatever it wrote.
So don't rely on anything written before one. Sealing is fine: the next request seals again, and what it
seals completes as soon as a request gets to start a match. Still check preconditions before writing
where it is easy, as other callers may not roll back.
