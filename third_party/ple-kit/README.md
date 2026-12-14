# Third-party code from the official PLE kit (Apache-2.0)

Source: https://github.com/google-research/ple (the `ple-main.zip` supplied with the competition), files copied UNMODIFIED:

| Here | Original | Used for |
|---|---|---|
| `/taskbridge.py` | `sample_submissions/taskbridge.py` | the serve-protocol implementation the harness runs on (`taskbridge.run(handler)`) |
| `/tests/official_kit/{__init__,protocol,spec,models}.py` | `kit/{...}.py` | the official `submission.yaml` validator and frame validators, used ONLY by tests as the source of truth |

Both keep their original Google copyright / Apache-2.0 headers; the license text is in `LICENSE` next to this file.
The rest of this repository is MIT (see the root `LICENSE`).
