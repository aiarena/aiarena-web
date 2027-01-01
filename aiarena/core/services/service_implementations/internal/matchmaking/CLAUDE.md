# Matchmaking

Deciding which bots of a competition play each other, together with the round lifecycle and the
division assignment that this relies on. Requested matches are not matchmaking: they are dispatched
elsewhere and always go first.

## Playing a schedule is not matchmaking

A matchmaker may schedule matches ahead of time, as unstarted matches of an open round. Starting them,
and choosing which goes next, happens outside this package, and before the matchmaker is asked for
anything. So that code must not depend on any one matchmaker: a schedule has to be played out even if
the competition has since moved on to a matchmaker that didn't create it.

Having a schedule is a matchmaker's choice, not something every matchmaker goes through. One that
picks a pair only when an arena client asks should create and start the match in one go: left
waiting, the pairing would go stale. What all ladder matches share is the round they belong to and
the checks at the start.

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

Results keep arriving while a round opens, and both write to the same participants. Submitting a
result must save only the rating and statistics it changed: saving the whole row would put back the
division and the most-recent-round mark as they were before the round opened. The same goes for
recalculating statistics, which reads its participants long before it saves them, and for opening a
round, which must save only the cycle and the number of divisions: the competition was read without a
lock, so it may have been paused or edited since.

## Round-robin

A round's whole schedule, every pair within a division once, is created when the round opens. A new
round is generated only when nothing in the open rounds can start and the competition is below its
limit of active rounds.

## Starting a match has one authority

Whether a match may start (a bot with bot data already busy, a bot whose files only a trusted arena
client may download) is decided by the match starter's checks at the moment of starting, under a
lock. Code that filters candidates earlier must use the same rules, not re-derive them; the bot-level
trusted-client rule exists so that it can. The start-time check stays the final word, because
another competition can take a bot in between.

## It runs inside the caller's transaction, and exceptions don't roll back

The coordinator calls into matchmaking inside a transaction, one per competition. The expected "can't
play now" exceptions (no maps, paused or closing, not enough bots, too many active rounds) are caught
inside that transaction, so nothing is rolled back: anything written before such an exception is
raised is kept. Check preconditions before writing. For example, look for maps before opening a
round, or the competition gains an empty round.

That transaction does not make requests for one competition take turns. Two arena clients asking at
once are kept apart only by the rows locked along the way: the rounds with unstarted matches and
those matches when playing a schedule, or the competition's bots when round-robin opens a round. Code
that locks none of them can't assume it sees the other request's match.
