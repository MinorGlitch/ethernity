# Independent Replace experiment

At commit `e9f0225c`, a standalone Textual widget handled shard selection,
preview, folder validation and review without either shared panel base class.

| Python lines | Original | Experiment | Change |
| --- | ---: | ---: | ---: |
| Replace choices | 476 | 352 | -124 |
| Replace panel | 267 | 333 | +66 |
| Opened-backup screen | 759 | 796 | +37 |
| Entire desk | 31,868 | 31,847 | -21 |

The simpler choices saved 124 lines. Reimplementing review and connecting it
to the opened-backup screen added 103. We kept the existing panel because the
alternative would leave two review paths to maintain for a net saving of 21 lines.

All 131 targeted tests passed. The two versions agreed on 3,500 scripted edits
and 36 frames covering 185,568 terminal cells. The comparison recorded 176
timeouts in 611 waits for the UI to settle, so it established no speed advantage.

The original implementation and comparison tools remain in Git at `e9f0225c`.
They require that revision of the host screen.
