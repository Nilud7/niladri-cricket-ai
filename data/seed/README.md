# Seed data

Cricsheet records every ball but not how a player bats or bowls, and it uses
scorecard names ("RG Sharma") rather than full names. The two files here fill
those gaps. They are small, hand-curated and committed to the repository.

## `player_attributes.csv`

One row per player. Applied by `scripts/build_db.py`, which resets every
player's attributes and then re-applies this file, so the database always
mirrors it.

| Column | Meaning | Allowed values |
| --- | --- | --- |
| `player_id` | Cricsheet register id. Optional; when given it is used instead of `name`. | 8 hex characters |
| `name` | Scorecard name exactly as Cricsheet writes it. Required. | for example `RG Sharma` |
| `full_name` | The name people actually type. | free text |
| `batting_hand` | | `left`, `right` |
| `bowling_arm` | Required when a category or style is given. | `left`, `right` |
| `bowling_category` | | `pace`, `spin` |
| `bowling_style` | | `fast`, `medium-fast`, `medium`, `offbreak`, `legbreak`, `left-arm-orthodox`, `left-arm-wrist-spin` |

Rules the loader enforces (a bad row stops the build with the row number):

- a spin style implies `bowling_category = spin` and fixes the arm
  (`offbreak` and `legbreak` are right-arm; the two `left-arm-*` styles are left-arm);
- a pace style implies `bowling_category = pace`;
- leave a cell empty when you are not sure. Empty becomes `NULL`, and the
  assistant then says the style is not recorded instead of guessing.

How the rows here were chosen: well-known IPL players, entered from general
cricket knowledge. Pace bowlers whose usual description varies between sources
(medium, medium-fast, fast-medium) have the style left empty on purpose and
only the arm and category filled in. **Treat this file as a starting point and
spot-check it.** After building the database, run:

```bash
python -m scripts.qa_db
```

It prints the share of deliveries with a known bowling style and lists the
most-used players who are still missing from this file, which tells you
exactly which rows to add next. The build itself prints any `name` in this
file that matched no player, which usually means a spelling difference from
Cricsheet.

## `team_aliases.csv`

Maps what people type ("RCB", "Delhi") to the exact team names stored in the
data. A franchise that changed its name has one row per name, so "RCB" finds
both `Royal Challengers Bangalore` and `Royal Challengers Bengaluru`. Rows
that point at a team not present in the database are ignored.
