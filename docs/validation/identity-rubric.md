# Identity Bake-off Rubric

## Engineering prerequisite

Run the identity fixture and bake-off commands as the same local user who has
completed `codex login`. No model credential belongs in the project environment
or repository. Before human scoring begins, retain the generated source, all
five complete run directories, and their manifests in the access-controlled
evidence set.

## Review procedure

For each run, compare the same source image with all three generated views:
front, three-quarter, and side. A score is not valid if any generated view is
missing.

Use the same three reviewers for all five runs. Each reviewer must score every
run independently and blind to the other reviewers' scores. Reviewers must not
discuss or copy ratings before the CSV is complete, and the same person must
not appear more than once for a run under a second name.

Build one blind review packet only after the five artifact runs pass the
artifact-only precheck. Give each reviewer their own numbered blank CSV and the
five contact sheets labelled only `A` through `E`. Do not give any reviewer the
blind map, another reviewer's file, or access to another reviewer's scores.
Each reviewer completes only their own file and returns it independently.

After all three reviewers have returned their completed files, the finalizer
maps the blind candidate labels back to run IDs and recomputes `total` and
`pass`. This normalization verifies format and arithmetic only: it cannot prove
that the named reviewers are real people or that their work was independent.

## Scoring

Score each criterion with an integer from 0 to 2:

- **0 — absent or contradictory:** the identifying feature is missing,
  materially changed, or inconsistent enough to suggest a different cat.
- **1 — partial:** the feature is recognizable but simplified, shifted, or
  inconsistent in at least one view.
- **2 — strong:** the feature is recognizably preserved and consistent in all
  views where it should be visible.

Apply that scale to these six criteria:

| CSV field | Criterion | What to compare |
| --- | --- | --- |
| `face_eyes` | Face and eye identity | Face proportions, muzzle, eye shape, eye color, and distinctive facial marks |
| `ears` | Ear identity | Ear size, shape, spacing, notches, tufts, and unique ear marks |
| `coat_anchors` | Coat-pattern anchors | Stable placement and shape of distinctive patches, stripes, socks, blaze, or other coat landmarks |
| `body` | Body proportions | Silhouette, apparent build, leg-to-body proportions, tail shape, and fur length |
| `accessories` | Explicit accessories | Correct presence, absence, color, and shape of a collar or other visible accessory |
| `cross_view` | Cross-view consistency | Whether the front, three-quarter, and side outputs depict one coherent cat without identity drift |

The maximum row score is 12. A review row passes only when:

- the recomputed total is at least 9;
- `coat_anchors` is greater than 0; and
- `cross_view` is greater than 0.

The scorer recomputes both `total` and `pass`; values supplied in the CSV are
evidence checks, not trusted inputs.

## Complete bake-off

A complete bake-off contains exactly five distinct run IDs and exactly 15
review rows. Every run must be scored by the same set of exactly three distinct
reviewers, once per reviewer. The gate passes only when at least 12 of the 15
rows pass (80%).

Anything incomplete, duplicated, malformed, or scored by a drifting reviewer
set is invalid evidence and must not be interpreted as a failed or successful
identity result.

## CSV format

`docs/validation/identity-scores.csv` uses exactly these fields, in this order:

| Field | Definition |
| --- | --- |
| `run_id` | Non-empty stable identifier for one generated three-view run |
| `reviewer` | Non-empty stable reviewer identifier |
| `face_eyes` | Raw integer score, 0–2 |
| `ears` | Raw integer score, 0–2 |
| `coat_anchors` | Raw integer score, 0–2 |
| `body` | Raw integer score, 0–2 |
| `accessories` | Raw integer score, 0–2 |
| `cross_view` | Raw integer score, 0–2 |
| `total` | Sum of the six raw scores, recomputed by the scorer |
| `pass` | `true` or `false`, recomputed using the row rule above |
