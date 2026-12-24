# Contributing to HF Courier

Thanks for helping. HF Courier is an emcomm file-sharing network for ham radio, licensed GPL-3.0.

## Reporting a problem
- In HF Courier, click **Report a problem**, write what happened, and save the zip. Send it to K7VDA on Telegram, or open a GitHub Issue and attach it.
- Say which HF Courier version, operating system, radio and band you were using.
- The report zip has logs scrubbed of personal data, but look it over before posting it publicly.

## Suggesting a feature
Open an Issue and describe the situation (what you were trying to do on the air), not just the feature.

## Code changes
- Fork the repository, make your change, and open a pull request.
- Keep HF Courier simple: radio control and PTT go through flrig; nothing may change the operator's settings or equipment on its own.
- Everything must stay legal under FCC Part 97 and ISED RBR-4: no encryption, publicly documented protocol, 500 Hz signal, station ID, band segment checks.
- If you change anything that goes over the air, update `PROTOCOL.md` in the same pull request.
- Run the tests (`python test_network.py`, `python test_limits.py`, etc.) before submitting.
- Don't include real callsigns, rosters or personal data in tests or examples; use made-up calls like W7AAA.
- By contributing you agree your code is released under the GPL-3.0.
