# HF Courier on-air test checklist

A short, shared test so every tester tries the same things. Two stations are enough (call them **Station A** and **Station B**); a third station (**Station C**) is needed only for the relay test. Pick one band and time when it's open between you (for example 40 m in the daytime).

**Before you start (both stations)**
- [ ] Install the same HF Courier version (title bar shows it).
- [ ] flrig running, radio in DATA/USB-D, ALC at 0, AGC as you normally run it.
- [ ] Settings: your callsign, country and licence class. Frequency table has the test frequency (**Edit**).
- [ ] Pick the frequency from the **Freq** dropdown. Log shows *"Tuned the radio to ..."*.
- [ ] **Tune** once and set TX drive so the ALC barely moves.
- [ ] Agree on who is Station A and B, and a time window (say 30 minutes).

**Tests** (write down for each: worked / didn't, the SNR shown, and anything odd)

| # | Who | Do this | Expect |
|---|---|---|---|
| 1 | A | **Call Out** | B's Stations heard shows A with an SNR (HFC) |
| 2 | B | **Call Out** | A's Stations heard shows B |
| 3 | A | **HFC? Roll Call** | B checks in (Network ON) within about 20 s; the roll call ends in about 35 s |
| 4 | A | Type a short text to B, **Send** | B gets it; A sees delivered |
| 5 | A | **New Message**: a 1-2 KB text file to B | The estimate line shows a time; B gets the file exact |
| 6 | B | **Find** A | A answers; B sees the path |
| 7 | A | **Connect** to B, chat a line, **Disconnect** | Green CONNECTED banner on both, then Not connected |
| 8 | B | Share a small file; A uses **Get file** | A gets it from B |
| 9 | A | **QSY TO ?** B to a second frequency | B gets the Yes/No; on Yes the OK goes out first, then B moves. A is asked before moving |
| 10 | A + C | With C out of A's reach but heard by B: A sends a short text to C | Goes through B; C gets it |

**After each test:** if something went wrong, click **Report a problem**, save the zip, and send it to K7VDA on Telegram with the test number.

**Rules while testing**
- Keep files to **2 KB or less**.
- Listen first; don't test on top of a net or another QSO.
- If anyone asks what you're doing: "HF Courier, an HF emcomm file-sharing network, test".
