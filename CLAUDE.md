# Working on DVD Maker

## The owner's rule: never remove a feature without approval

Do not remove, hide, rename away or replace any feature, setting, button, page, option or
behaviour without first telling the owner (Jetring1992) exactly what would go, and getting
their approval. This includes "cleanups", simplifications and refactors that would drop
something as a side effect.

- If a change would remove or change how something existing works, stop and ask first.
  Name each thing that would leave and say why.
- Accidental losses count too. Before pushing a UI change, check that existing controls still
  show where they should (for example: Season box for TV shows, Disc Planner controls, the
  Menu Designer's picture picker, Logs, Queue buttons).
- `tests/test_features_stay.py` lists the controls that must stay on the page. If a test there
  fails, something was lost: put it back, or ask the owner before changing the list.
  Never edit that list just to make a test pass.

## Practical notes

- Run the tests before every push; don't push if any fail.
- Tell the owner what changed in plain words after each update, and that they need to
  Force Update the container in Unraid.
