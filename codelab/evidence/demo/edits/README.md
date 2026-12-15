# Demo edit outputs

`demo/edit_take.py` runs after a take has been recorded and its manifest written, so its small outputs
(captions, narration, youtube.md, devpost.md, edit.json) are not part of the take's manifest. The demo stream had
copied them into the take's evidence directory, where they failed the manifest check as files added after the run.
The integrator moved them here unchanged, one folder per take run id. edit.json records the sha256 of the master
(the take's raw.webm, listed in the take manifest) and of the final cut.
