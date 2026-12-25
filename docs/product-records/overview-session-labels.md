# Show what Overview counted

Related to [#7174](https://github.com/vivekchand/clawmetry/issues/7174).
The [session count contract](unclassified-session-counts.md) already defines
the unit and the success rate.

## Problem

A local user can send two requests in one session. Overview calls that
session a task and labels a rolling 24 hour query as today. While a session
is waiting for a label, the card can show a red zero percent success rate
and the details can say that everything ran clean. Neither tells the user
what was measured.

## Requirements and checks

1. Show the session total returned for the last 24 hours. One session with
   two requests counts once. Check the singular and plural against the
   summary route and the rendered card.
2. Show unclassified sessions explicitly. Keep them in the total. Show the
   API success rate only when at least one session contributes to it.
   Exercise a pending label, a later result, a real zero rate and a mix of
   outcomes in the tile test.
3. Distinguish a successful empty read from an unavailable one. Describe
   only the two lists the details actually show, including their row limit.
   Keep the retry action, partial results and runtime switching covered by
   the existing read failure and runtime tests.
4. Supply English catalog entries and readable fallbacks for the card.
   Announce updates and let a keyboard user open and close the details.
   Check the rendered labels, expansion state and retry in a browser.

## Design and limits

Use the existing template and tile loader. Read the counts from the same
summary response. Success, failure, a repeating loop and a stuck tool are
the four outcomes that contribute to the rate. A numeric zero alone cannot
tell us whether any of those outcomes occurred. Do not estimate a rate
from the two short detail lists or infer request counts from events.

Keep the existing endpoint fields, read limits, runtime filters, timing,
classification, daemon and license behavior. This is a display change.
No extra queries or data migrations. Other languages can use the existing
English fallback until their catalogs are translated.

## Risk and rollback

Long labels can wrap on narrow screens. Check a narrow viewport and make
sure the details button and Retry each perform just their own action.
Revert the view change to restore the old wording and interaction.
