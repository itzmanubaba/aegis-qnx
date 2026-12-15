# Demo narration and captions: how they are made

The voice-over and captions are **not** written here any more. Earlier versions of this file had
hand-typed timestamps and absolute claims that the measurements did not support (DEMO1-08,
DEMO3-05, HONESTY1-02). They are now generated per take:

| What | Source | Generator |
|---|---|---|
| Beat order, timing, dependencies | `demo/aegisdemo/storyboard_v1.py` (variant B: the shipped 2-DOF stack) and `storyboard_v2.py` (contract §11.3 ICU/eFAST arc) | `demo/record_demo.py` |
| Live on-screen captions during the take | Beat `live_*` templates, filled from `verdict.facts` (values read from the running system: target label, platform, redundancy, watchdog period) | `record_demo.py` |
| Burned-in captions, `captions.vtt` / `.srt` | Beat `subtitle` templates, filled from the take's `verdict.json` (`measured.*`, `scoreboard.*`, `summary.text`) | `aegisdemo/captions.py` |
| Voice-over | Beat `narration` templates, filled the same way, spoken by CMU Flite (voice `slt`), labelled **SYNTHETIC VOICE** on screen | `aegisdemo/narration.py` |
| Receipts card | The take's gates and scoreboard (✓ held, ✗ failed, ? inconclusive, – not exercised) | `aegisdemo/cards.py` |
| YouTube title, description and chapters; Devpost text | The verdict, the cut plan and the sha256 of the master and of the final cut | `aegisdemo/publish.py` |

Rules the generators enforce (tests in `demo/tests/`):

* No digit appears in any template outside a `{{verdict.…}}` placeholder (`test_templating.py`).
* Every number in captions, narration and card cells occurs in the verdict (`test_captions.py`).
* A value that was not measured (missing or null) stops the caption or line from rendering. The
  edit reports the cue as skipped and never fills in a guess.
* A narration line that does not fit its beat is sped up by at most 1.25x. If it still does not
  fit, it is dropped and reported as `too_long` in `narration.json`.
* No "unedited" claim: the take carries `Recorded live · raw take · run <id>`, and the cut carries
  `Recorded live · edited for length`. The one replay is labelled `REPLAY of run <id> · 0.25x`.
* Mock takes show `LINUX MOCK TARGET — NOT QNX` as a red chip, and the gate `G-ALL-mock-label`
  reads it back from the page.

## Wording guidance for the templates

* Say what this take measured, not what the design promises. For example: "the arm spends
  {{…raw_violation_s}} seconds past its limit".
* The arm is simulated, and so is the patient. The policy in the v1 stack is a scripted reference
  controller, not a neural network. The labels on screen say so.
* No comparisons with other operating systems and no performance claims about one. The QNX
  licence for this project is non-commercial, and the claims would not be measured.
* No guarantee or certification wording. The disclaimer is
  `Design vocabulary only. Not certified. Not a medical device.`
