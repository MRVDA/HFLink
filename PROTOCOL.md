# HF Courier protocol specification

Version: HF Courier 1.9.5 (development). This document, together with the source code `hfcourier.py`, is the public documentation of the HF Courier technique, as required for amateur data emissions by FCC 47 CFR 97.309(a)(4). Nothing in the protocol is secret or proprietary. **1.9.5 changed the frame format: it doesn't work with 1.9.4 or earlier.**

## 1. Signal

* Upper sideband. Each signal is 500 Hz wide, on one of four channels (centres 600, 1200, 1800, 2400 Hz; 1200 = main, see 8c). The frequencies below are in the engine's internal frame, main channel at 1500 Hz (1250–1750 Hz); the audio is shifted to the real channel on the way in and out. Occupied bandwidth 500 Hz, well within the 2.8 kHz HF data limit, and also within the 500 Hz limit of 97.221(c) for automatically controlled stations.
* **Second channel** (file fill only, §8a): the same signal moved down to 600–1100 Hz (centre 850 Hz). Each station still sends one 500 Hz signal at a time.
* Internal sample rate: 8000 Hz.
* A frame is a preamble, then one coded block (and, for OFDM levels, the OFDM data). Several frames can be sent in one transmission, separated by 40 ms of silence.

## 2. Preamble (sync) and frame format

14 symbols of 7-tone FSK, 62.5 baud (128 samples each), tone spacing 62.5 Hz. Tone *t* (0–6) is at 1500 + (t − 3)·62.5 Hz. **The tone pattern names the frame format** (pattern number = format number, `PRE_PATTERNS` in the source; any two patterns share at most 4–5 tones at any time or frequency shift). Receivers use it for frame detection, timing and frequency offset (±47 Hz coarse, then refined from the phase drift), and to know how long the coded block is. Each symbol's tone energy is normalized on its own before the 14 symbols are added up.

| Format | Name | Used for | Modulation | Code | Data segments |
|---|---|---|---|---|---|
| 0 | ACK | frames without payload (ACK, NAK) | 16-MFSK 31.25 Bd | 1/2 | none |
| 13 | ACK3 | the same, recommended level 3 or higher | 8-MFSK 62.5 Bd | 3/4 | none |
| 1 | CTL | short control (≤ 24 bytes) | 16-MFSK 31.25 Bd | 1/2 | 1 × 24 |
| 2 | CTL2 | control ≤ 48 bytes | 16-MFSK 31.25 Bd | 1/2 | 1 × 48 |
| 14 | CTL3 | control ≤ 48 bytes on a good link (level 3+) | 8-MFSK 62.5 Bd | 3/4 | 1 × 48 |
| 3 | HF1 | data / control ≤ 98 bytes | 16-MFSK 31.25 Bd | 1/2 | 1 × 98 |
| 4 | HF2 | data ≤ 98 bytes | 8-MFSK 62.5 Bd | 1/2 | 1 × 98 |
| 12 | HF2x2 | control ≤ 196 bytes | 8-MFSK 62.5 Bd | 1/2 | 2 × 98 |
| 5 | HF2x4 | control ≤ 392 bytes | 8-MFSK 62.5 Bd | 1/2 | 4 × 98 |
| 6 | HF3x2 | data ≤ 196 bytes | 8-MFSK 62.5 Bd | 3/4 | 2 × 98 |
| 7–11 | HF4–HF8 | OFDM data | header block (8-MFSK 62.5 Bd, 1/2), then OFDM (§4) | | |

A sender uses the shortest format that fits the payload at the frame's level or any more robust level.

## 3. Coded block (header and data together)

* Content: the 9 header bytes below, then each data segment (fixed size for the format, zero padded) followed by its own CRC-16/CCITT (init 0xFFFF).
* FEC: convolutional code K=7, generators 133/171 (octal), 6 tail bits; rate 3/4 puncturing [110/101]. The receiver uses soft-decision Viterbi decoding; soft values come from the tone energies (log-sum-exp over the tones carrying a 0 or a 1 in each bit).
* **Interleaving over the whole block:** coded bit i is sent at position `perm[i]`, `perm = default_rng(n·16 + format).permutation(n)` (numpy), n = number of coded bits. Fill bits use `default_rng(7)`.
* MFSK: tone k at `1500 − spacing·M/2 + spacing·(k + 0.5)` Hz (spacing = baud), continuous phase, Gray coded.
* A block whose header CRC fails is kept for 40 s; if the next block with the same pattern (same station, frequency within 15 Hz) also fails, the soft values of both are added and decoded again (Chase combining).

| Byte | Field |
|---|---|
| 0 | frame type (see §6) |
| 1 | high nibble: speed level 1–8 (ACK: the level the receiver recommends); low nibble: flags (1 = another frame follows in this transmission, 4 = sender has more data) |
| 2 | session id (0 = not part of a connection; file fill: the fill's id) |
| 3 | sequence number |
| 4–5 | payload length in bytes (big-endian). In ACK frames, bytes 4–5 and 6 together hold a 24-bit bitmap of the chunks received |
| 6 | auxiliary (file fill data: sender number 1–2) |
| 7–8 | CRC-16/CCITT over bytes 0–6 |

## 4. Speed levels

| Level | Modulation | Code | Data per frame | Air time | Used from (SNR, 2500 Hz) |
|---|---|---|---|---|---|
| HF1 | 16-MFSK, 31.25 baud | 1/2 | 1 chunk (93 bytes) | 14.3 s | always |
| HF2 | 8-MFSK, 62.5 baud | 1/2 | 1 chunk | 9.6 s | −1 dB |
| HF3 | 8-MFSK, 62.5 baud | 3/4 | 2 chunks | 12.2 s | +3 dB |
| HF4 | OFDM, QPSK | 1/2 | 4 chunks | ~10.7 s | +8 dB |
| HF5 | OFDM, QPSK | 3/4 | 6 chunks | | +12 dB |
| HF6 | OFDM, 16QAM | 1/2 | 8 chunks | | +15 dB |
| HF7 | OFDM, 16QAM | 3/4 | 12 chunks | | +19 dB |
| HF8 | OFDM, 64QAM | 3/4 | 18 chunks | | +24 dB |

The thresholds were set from tests with HF fading (Watterson two-path: good 0.5 ms/0.1 Hz, moderate 1 ms/0.5 Hz, poor 2 ms/1 Hz). The ARQ also moves down when chunks are lost.

**OFDM levels (HF4–HF8):**
* 16 subcarriers: FFT bins 41–56 of a 256-point FFT at 8 kHz, i.e. 1281.25–1750 Hz, 31.25 Hz apart.
* Cyclic prefix 32 samples; symbol length 288 samples (36 ms).
* A known QPSK pilot symbol starts the frame and **follows every 3 data symbols** (so 1–2 Hz Doppler can be tracked); one more pilot ends the frame. Pilot phases: π/4 + π/2·[0,2,1,3,3,0,2,1,1,3,0,2,2,1,3,0].
* Coherent detection with pilot interpolation. QAM uses Gray mapping per axis.
* FEC: the same convolutional code, rate 1/2 or 3/4, interleaved over the whole OFDM frame with `default_rng(n).permutation(n)`.
* The payload is divided into 98-byte chunks, each followed by its own CRC-16/CCITT.

## 5. Data chunks and selective-repeat ARQ

Each DATA frame carries as many 98-byte chunks as its level holds (1 at HF1–HF2, 2 at HF3, 4–18 at HF4–HF8). Chunk layout:

| Bytes | Field |
|---|---|
| 0 | message id |
| 1–3 | byte offset in the message (23 bits) + bit 23 = this chunk ends the message |
| 4 | data length n |
| 5… | n data bytes (zero padded to 98 bytes except the last chunk of a frame) |

The receiver answers with ACK (seq = the DATA's seq, level = the speed level it recommends, bitmap = which chunks arrived). The sender resends only the missing bytes. A turn can carry ACK + DATA in one transmission. If a whole frame is lost, the sender times out (default 5 s) and resends at a lower level, up to 8 retries.

**Application message (before chunking):** byte 0 = 0x01 if the rest is zlib-compressed (RFC 1950/1951, public), else 0x00. Then:
* `T` + UTF-8 text (live chat)
* `F` + name length + name + bytes (file, legacy)
* `M` + JSON `{"subj","text","files":[{"name","size"}]}` + `\n` + the attachment bytes, concatenated (message with attachments)
* `R` + JSON `{"src","dst","id","hops","via"}` + `\n` + inner message (routed through relays)

### 5a. Signal report (2.0.6)

Each station tells the other how well it hears it, so both know both directions instead of
assuming the path is the same each way. The report is how the sender hears the other station now,
in whole dB:

* **CONREQ, CONACK, DATA, NAK, DISC, DISCACK, POLL:** the spare header byte (`aux`) = SNR + 128
  (1-255). 0 = no report (older versions send 0). In a CONREQ it is how the caller last heard the
  called station (Stations heard, last 10 minutes), if it has.
* **ACK:** bits 18-23 of the 24-bit chunk bitmap = SNR + 21 (1-63; 0 = none). HF8 uses 18 chunks at
  most, so these bits are free; older versions ignore them.

Uses: the speed a station sends at after a connect (from how the other station hears it), the
minimum SNR to start a file (both ways), and the keep-going minimum during a file.

### 5b. Repeats of a damaged block (2.0.9)

A repeated DATA frame has a new header (sequence number, report) but the same coded data, and the interleaver is
the same for a given frame format. A receiver keeps the soft bits of a block that failed its CRC (for 120 s of
listening) and adds the data bits of the next copy to them; header bits are never added across different headers.
NAK ("heard you, data damaged") proves the link is alive: it resets the sender's retry count. After 8 NAKs in a
row the sender pauses the file.

## 6. Frame types

| Type | Name | Payload (UTF-8 unless noted) |
|---|---|---|
| 2 | ROLLCALL | `NCS|open_positions|CALL1,CALL2,…|text` |
| 3 | CONREQ | `FROM>TO` |
| 4 | CONACK | `FROM>TO[|Vversion]` (2.0.8: e.g. `|V2.0.8`; older versions ignore it) |
| 5 | DATA | chunks (§5) |
| 6 | ACK | none (bitmap in the header; 2.0.6: signal report in its top 6 bits, §5a) |
| 7 | NAK | none |
| 8 | DISC | `FROM>TO[|SB:s][|BIG:kb][|Vversion]` |
| 9 | DISCACK | `FROM>TO` |
| 10 | ID | `CALL|ID` |
| 11 | UNPROTO | `FROM>TO|text` (broadcast message) |
| 13 | ROLLACK | `NCS|CALL1,CALL2,…[|Rr,Nn,Gggggg]` (stations logged so far; optional: second-chance round r with n groups starting g ms after the end of this frame) |
| 14 | FIND | `ORIG|TARGET|query id|hops left|RELAY:snr,…` |
| 15 | FOUND | `FROM|TO|ORIG|TARGET|query id|RELAY:snr,…|target snr` |
| 16 | FREQ | `REQUESTER|file name|query id|codes` (file request, §8a; codes = 4 hex digits per named station, in answer order; may be empty) |
| 17 | FHAVE | `HOLDER|query id|size (hex)|SHA-1 first 8 hex` (1.9.11; the older `HOLDER|REQUESTER|query id|size|sha|snr` is still understood) |
| 22 | FNEXT | header only: session id = query id & 255, `aux` = the turn being called (0-99 = place in the request's list, 100+ = open turn) (1.9.11) |
| 18 | FILL | `REQUESTER|query id|HOLDER,level,blocks|HOLDER,level,blocks` or `REQUESTER|query id|DONE` |
| 19 | FDATA | chunks: block number (3 bytes), length (1 byte), up to 93 file bytes |
| 23 | POLL | header only, sent in a link: `seq` = the DATA frame that got no answer (2.0.1). The other station repeats its ACK for that frame, or sends NAK if it never got it |
| 24 | BUSY | `FROM>CALLER|PEER` (2.0.1): FROM is in a link with PEER and can't take CALLER's connect now. CALLER stops calling and tries again later (not counted as a failure) |
| 25 | HAVE | `sha8` (2.0.2): "have it?" for a file sent over a live link. Sent in the same transmission as the file's first DATA frame, at the same level. No answer = need it (the file is already coming) |
| 26 | HAVEA | `sha8` (2.0.2): "have it, stop". The receiver already has exactly this file; it says so in its next two turns. The sender stops sending that file. It waits for the end of the transmission the HAVE came in before answering (2.0.8) |

## 7. Roll call check-ins (narrow parallel channels)

### 7.0 Fast roll call (2.0.9)

* ROLLCALL: `NCS|7||text|Fnn,Gnnnnn`: no names. `F` = number of spots: 14 (spots 0-6 = the 7 narrow channels of channel 2, spots 7-13 = the same 7 on channel 1, 600 Hz lower) or 7 (channel 2 only). `G` = ms from the end of the frame to the group. Older versions ignore `F` and see a roll call with 7 open positions in one group.
* Spot = (place in the imported group roster, or CRC-32 of the callsign) mod (spots). Every station checks in at once, 0.2 s after the group opens. Net control listens 13.2 s.
* ROLLACK: `NCS|CALL1,CALL2,…|Rr,Nn,Fnn,Gnnnnn`. All calls logged so far while there are 5 or fewer, else only those not listed before. With `R`, n more groups (1, 2 or 4) start G ms later, 15 s apart; stations not logged answer in a new spot (first retry with n > 1: same rule, mod spots × n; otherwise random). Without `R` the roll call is over.
* Another group opens after the first one (unless everyone on net control's list was logged), and as long as signals with clean sync at both ends can't be read (stations on the same spot), at most 4 more, and not after two groups in a row with nobody new.
* A group in which no spot rises above the noise beside and between the channels in its first 5 s ends the roll call.
* Check-ins heard up to 4 minutes after the roll call still count.
* A check-in below −22 dB, or whose text isn't shaped like a callsign (and isn't known), is discarded as noise.

### 7.1 Roll calls from older versions (still answered)

* After a ROLLCALL ends, check-ins are sent in groups of 7, at the same time, on 7 channels 70 Hz apart: channel k has tone 0 at 1500 + (k − 3)·70 − 27.34 Hz.
* Roster position p uses group ⌊p/7⌋ and channel p mod 7. Groups are 11.4 s + 1.6 s apart, timed from the end of the ROLLCALL frame, so no clock synchronization is used. Stations not on the roster pick a random free position.
* Groups start every 15 s (one JS8 period); the ROLLCALL carries the gap to group 1 (`G`), so receivers need no clock.
* Open positions: at least the setting (7 by default), and at least 1.5 × the HF Courier stations the NCS heard in the last 2 h that aren't on its roster.
* **Second chance:** if a roster station is missing or any newcomer checked in, the ROLLACK carries `R1,Nn,Gg`: n groups (2 if 5 or more newcomers, else 1) start g ms after the ROLLACK. Every station not in the list checks in again at a random position in those groups, and so does a station that hears the list but missed the ROLLCALL (once per NCS per 5 min). The NCS repeats this up to 3 rounds while each round logs someone new; the last ROLLACK has no `R`.
* Each check-in: 8-FSK, 7.8125 baud, tone spacing 7.8125 Hz (62.5 Hz wide), Costas sync (7 symbols) at the start and at the end, 75 data symbols.
* Data: callsign (10 chars) + status (8 chars), packed base-40 (alphabet ` 0-9A-Z/.-`) into 12 bytes, + CRC-16, + RS(28,14). Each station shifts its tones by the frequency offset it measured on the ROLLCALL, so that it lands on the net control station's channels.

### 7a. HFC? answers, Call Out and the report signal

* A ROLLCALL payload has a 5th field of comma-separated flags: `S` = HFC? (every station also sends a report after its check-in); `Gnnnnn` = milliseconds from the end of the ROLLCALL frame to the start of group 1. Net control starts the ROLLCALL on a 15 s JS8 period of its own clock and chooses G so group 1 starts on the next period; groups are 15 s (one JS8 period). Receivers count from the received frame plus G, so their clocks don't matter.
* With `S`, after the last check-in group the same number of groups follows again. Each station sends its report on the **same group and channel** as its own check-in, with the same frequency correction.
* **Report signal:** identical to a check-in (8-FSK, RS(28,14), CRC-16). The 12 data bytes hold a number V at or above 40^18, which check-ins never use. V − 40^18 = `1` (marker, bit 91) · reporter hash (16 bits) · 3 × entry (25 bits). Entry = heard-station hash (16 bits) · SNR code (5 bits: SNR = 2·code − 30 dB) · age code (4 bits). Age codes 0–15 mean heard less than 1, 2, 5, 10, 15, 20, 30, 45, 60, 90, 120, 180, 240, 360, 720 minutes ago, or longer (15). An all-zero entry is empty. (1.9.x reports without the marker: reporter hash · 3 × (hash 16 + SNR+30 6 bits); still decoded.)
* **Entries:** the last 3 HF Courier stations the reporter heard on this band (most recent first), not counting the station that asked.
* **Call Out:** two narrow signals sent at the same time on two random channels: a check-in with status `CO` (gives the caller's full callsign) and a report (its last 3 heard). It starts on a 15 s JS8 period if the operator kept JS8 timing on.
* **Always listening:** besides roll-call windows, every station decodes the last 17 s of audio every 4 s, so Call Outs and roll calls whose start it missed are heard at any time. Decoding never depends on clock timing. A station that hears check-ins or reports of a roll call whose ROLLCALL frame it didn't hear sends a Call Out once that activity has been quiet for 30 s (at most once per 5 min).
* Callsign hash: `CRC-32(callsign in upper case) & 0xFFFF`, with 0 replaced by 1. Receivers match hashes against every callsign they know (roster, roll-call list, stations heard, links). A hash that is unknown or ambiguous is ignored.
* **Decoding:** after decoding all signals it finds, the receiver subtracts each one (least-squares fit of the known tone, amplitude and phase, per symbol) and decodes the remainder again, so a weak signal next to a much stronger one is found.
* SNR measurement (for check-ins and reports): after decoding, the receiver rebuilds the tones that were sent and refines timing (to 2 samples) and frequency (parabolic peak, ±1.5 Hz). It then measures Hann-windowed power in each of the 8 tone bins per symbol. Signal = mean power of the sent tone. Noise = median power of tone bins at least 2 tones away, divided by ln 2. SNR(2500 Hz) = 4.8 × Ps / (1024 × Pn).

### 7b. HF Courier commands over JS8Call

When JS8Call is running, HF Courier sends these as ordinary JS8 messages through JS8Call's TCP API (`TX.SEND_MESSAGE`) and reads every directed message JS8Call decodes (`RX.DIRECTED`), plus undirected messages, which arrive frame by frame as band activity (`RX.ACTIVITY`, put together per audio offset up to the end-of-message mark). JS8Call does its own transmitting and timing and puts the sender's callsign in front of every **addressed** message (`W7ABC: @MYNET HFC?`); bare free text goes out with no callsign. So net-wide commands always go to one of the operator's JS8 groups, never @ALLCALL (2.0.2); with no group set they aren't sent through JS8Call. Receivers act on HFC?, HC20 and HC30 only when they're addressed to one of their own groups (or bare); replies addressed to a station are always accepted. SNR is in dB (2500 Hz), times are UTC `HHMM`.

| Message | Sent by | Meaning |
|---|---|---|
| `GROUP HFC?` | anyone | HF Courier stations: who are you hearing? |
| `CALLER HFC C1 S1 T1 C2 S2 T2 C3 S3 T3` | every HF Courier station that heard the HFC?, after 0–3 periods at random | the last 3 HF Courier stations heard |
| `GROUP HC20 C1 S1 T1 ...` | Call Out | I'm here; the last 3 HF Courier stations I heard |
| `GROUP HC30 TARGET` | Find | who can reach TARGET? |
| `CALLER HC31 TARGET [H1 S1 H2 S2 ...]` | the target (no hops, within 1 period) or a station with a measured path (hops H with the SNR of each hop, ending at TARGET; after 1–4 periods, strongest path first) | path offer |
| `CALL HC40 FREQ` | QSY TO ? | please QSY to FREQ MHz (the operator answers Yes/No; nothing happens after 10 s) |
| `CALL HC41` | answer to HC40 | OK, going there |

* Only stations that send these commands are HF Courier stations. Other JS8 traffic is ignored and never enters Stations heard or the routing map.
* A station that hears `HFC` answers to a caller whose `HFC?` it didn't hear sends `HC20` once the answers have been quiet for 45 s.
* A station that hears an `HC31` for the same caller and target that is at least as good as the one it was about to send drops its own.
* 2.0.9: GROUP is `@HFC` for everyone; `HFC?`, `HC20` and `HC30` to any group except @ALLCALL are accepted. They go out on HF Courier's own signal first: roll call and Call Out always both ways, Find through JS8 only without an answer. HF Courier's own frames: HFC? = ROLLCALL (7.0); HC20 = Call Out (7a); HC30/HC31 = FIND/FOUND (8); HC40/HC41 = UNPROTO text `HC40 FREQ` / `HC41`.

## 8. Network (relay) operation

* All routing information is kept **per band** (from the dial frequency): Stations heard, links, routes and failed hops on one band say nothing about another.
* **FIND** is answered, never passed on blindly:
  * The **target** answers with FOUND 0.3–1.5 s after the FIND, and repeats the same FOUND once 12–14 s later.
  * A station with **Network ON** answers only if it has a **measured path** to the target on this band, from its own Stations heard and links: direct, or through known stations, with every hop −8 dB or better. Its FOUND carries the whole path: itself (with the SNR it hears the searcher at, from Stations heard) and every hop to the target with its SNR. It waits 6 s (the target's window) plus up to 10 s (shorter for faster paths) plus 0–1 s random. If it hears another FOUND for the same search whose estimated delivery time is no more than 5 % worse than its own, it doesn't send.
  * Stations without a measured path **don't transmit**.
* The originator waits 20 s after the first FOUND (up to 45 s in total), then chooses the path with the shortest estimated delivery time for the waiting messages: for each hop, size × 8 / est_bps(SNR) + 20 s link setup. For the first hop it uses its own Stations heard value when it has one. With no answer it searches once more. If its own links then still give a path with every hop −9 dB or better, it uses that path; only otherwise does it report that no station had a path.
* Hop SNR: each hop uses the weaker of its two directions, but a direction measured more than 10 minutes before the other is ignored. A hop measured in only one direction counts 3 dB weaker. Hops below −9 dB are never used. A decoded CONACK, DATA or ACK refreshes both directions (the link works both ways). A hop that didn't answer a full connect attempt is avoided for 30 minutes.
* A destination heard directly within 2 h, with a hop SNR of +3 dB or better, is connected to directly without a FIND.
* Paths known without a search (heard stations, HFC? answers, Call Outs, earlier answers) are used directly only if every hop is +3 dB or better. Otherwise a FIND is sent first, and the known path competes with the answers. It is used as the fallback if no answer comes.
* **Store-and-forward:** routed messages (`R`) are delivered over normal ARQ links, one hop at a time. Each relay stores the message, then connects to the next hop.

## 7b. Roll call nobody answers (2.0.8)
When every check-in position has passed, no check-in was decoded and the calling channel stayed quiet, the net control station ends the roll call: it doesn't wait for the heard lists, sends no ROLLACK and starts no second round. If anything was heard on the channel, the roll call runs in full.

## 8d. HAVE?, resume and limits (1.9.9)
These ride inside a normal ARQ link as small application messages (the first byte of the message body says which):

* **H** `? QID:sha8 QID:sha8 ...` (2.0.2; older versions send `HAVE? ...`, and both are read the same: the first word is skipped) - sent by the delivering station right after the link is up, for every message that is a file (has an attachment, or is over 300 bytes). `sha8` = first 8 hex digits of the SHA-1 of the routed message body.
* **h** `QID ST QID ST ...` - the answer. ST = `HV` (has it), `DL` (delivered to its destination: a D2D in the archive), `NE` (needs it) or `P<ranges>` (holds part of it: byte ranges of the coded message, e.g. `P0-4096,5000-6143`, end exclusive). Only NE and P items are sent; P items start with those bytes marked as already acknowledged. No answer within 60 s (an older station): everything is sent.
* After the answer, the files it needs (NE or P) follow in the order they were asked about, so the receiver knows which file each incoming message is (no extra frame). If the link drops it keeps the part that arrived (48 h) and answers `P...` next time. (A `K` message `QID|sha8` naming the next file is also understood.)
* **Same contents, other name (2.0.8):** `sha8` of a HAVE frame is the SHA-1 of the file's contents only (before: of name and contents). The receiver compares it with the files in its Received files folder and those received this session. For routed messages, the question to the message's destination also lists the contents of each attached file: `QID:sha8:c1+c2...`. The answer `F0+2` means "I have files 0 and 2 of it": the message then goes with those files left out (`"size":0,"have":"sha8"` in its file list). A relay is never asked this, since it needs the whole message. Older versions answer NE and get everything.
* **Files over a live link (2.0.2):** no question first. A HAVE frame (type 25, `sha8` of the file message) goes out in the same transmission as the file's first DATA frame. If the receiver already got exactly that file over a link, it answers HAVEA (type 26) in its next two turns and the sender stops. If either frame is lost the file simply goes through, and the receiver doesn't save a second copy. (2.0.1 asked `HAVE? F-sha8:sha8` first and waited; 2.0.2 still answers that from older senders.)
* **Stand by (2.0.1):** when more files for the same station wait behind the cooldown, the sender's DISC carries `|SB:<seconds>` after the callsigns. The receiver shows "Stand by for m:ss". Older versions ignore it.
* **Are you there? (2.0.1):** the first time a DATA frame gets no answer on a link of 0 dB or better, the sender sends POLL (header only, HF1) instead of the whole frame again. Lost ACK: the receiver repeats it and nothing is resent. Lost DATA: the receiver answers NAK and the frame is sent again. No answer to POLL: the normal retries follow.
* **Size refusal:** a receiver that gets more than its file size limit (+1 KB) sends DISC with `|BIG:<KB>` after the callsigns. The sender holds the message with that reason and doesn't retry.
* **Limits (sender side):** a file message waits while the cooldown or the TX duty limit is active, or while the first hop's SNR is under the minimum (held in the Outbox after 30 min). One file per link. A file still sending after the max time per file is stopped (DISC) and resumes later.
* **Calling channel:** CONREQ goes on channel 2 unless session frames of another link were decoded there in the last 20 s; then the next channel in the order 1, 3, 4.
* **Network OFF:** no frame is sent without an operator action, except replies to a station that calls this station by name (CONREQ to it, FIND for its call) and the link itself once it is up.

## 8c. Channels, partial files, FLMSG (1.9.7)

* **Channel plan:** four 500 Hz channels; centers are the main channel's center plus -600, 0, +600, +1200 Hz.
  Main = 1200 Hz, so channels sit at 600 / 1200 / 1800 / 2400 Hz (350-2650 Hz in all). Frames are the same on
  every channel (the engine works at 1500 Hz internally and shifts audio in and out).
* **Calling channel:** roll calls, Call Outs, notes, FIND/FOUND, FREQ/FHAVE/FILL and UNPROTO go on channel 2.
* **Sessions:** a CONREQ may go on any channel the caller may use (first clear one in the order 2, 1, 3, 4). The
  called station answers and the whole session stays on the channel the CONREQ arrived on; session frames
  heard on another channel are ignored.
* **Get file:** holder k in a FILL frame sends its FDATA on channel 2, 1, 3, 4 for k = 0..3. A holder entry with
  no block ranges keeps its place (and channel). Offers are called one turn at a time (FNEXT, 1.9.11, see 8a).
* **Listen before transmit** per channel (preamble detection or band energy 3x above that channel's noise).
* **Turn order** (no airtime): with 4+ stations heard in the last 120 s, the wait after the channel clears is
  1.0 s + 1.5 s x place in line, where the line is the imported group roster order of the stations heard
  (plus us), rotated by floor(wall clock / 15 s), guests after members; EMERGENCY waits 0.3-0.8 s.
* **Partial files:** stations record FREQ (name, id), the first FHAVE (size, checksum), FILL (frame sid -> id)
  and keep FDATA blocks of that sid; the file is saved when all blocks are present and its SHA-1 check
  matches. A Get file whose offer matches a partial file's checksum starts with those blocks filled in.
* **FLMSG wrap format** (read from fldigi's text): `[WRAP:beg][WRAP:lf|crlf][WRAP:fn NAME]TEXT[WRAP:chksum XXXX][WRAP:end]`,
  XXXX = CRC-16/MODBUS (poly 0xA001 reflected, init 0xFFFF) of `[WRAP:fn NAME]` + TEXT, upper-case hex.
* **fldigi link:** XML-RPC `text.get_rx_length` and `text.get_rx(start, length)` only (read-only).

## 8b. Held traffic, D2D, missing link and pickup (1.9.6)

* **Queue ID:** every message gets a 4-character ID (`23456789ABCDEFGHJKLMNPQRSTUVWXYZ`) when it is created, kept in the routed header's `id` through every relay.
* **Notes** ride along with a Call Out (native T_NOTE = 20, payload `CALL|notes`, or after `HC20` over JS8Call). Tokens:
  * `TW:A,B` - traffic waiting: I hold messages for A and B.
  * `D2D:Q-D,...` - message Q was delivered to destination D (sent in Call Outs for 6 h after delivery).
  * `CC:D` - I can carry traffic for D (offer; valid 30 min).
* **D2D:** a station that hears `Q-D` moves its own held copy of message Q for D to its Archive ("D2D D"). Other messages for D are kept.
* **Missing link:** a Network ON station that hears `TW:D` and has a measured path to D (every hop -8 dB or better) and hears the holder at -8 dB or better sends `CC:D` after 2 s + up to 20 s (shorter for better paths) + random, unless it hears another station's `CC:D` first. The holder hands its held traffic for D to the first carrier it hears (own traffic always; traffic held for others only with Network ON).
* **Pickup:** a station that hears `TW:` naming itself asks the holder for it (T_PICKUP = 21, `REQ|HOLDER`, or `HOLDER HC51` over JS8Call) - automatically with Network ON or *auto pickup*, otherwise from the Forward box button. At most once per 10 minutes per holder. The holder then sends it directly.
* **Network OFF relay:** routed traffic accepted by a Network OFF station is held in its Forward box until the operator clicks Forward.
* **Network OFF and HFC? through JS8Call (2.0.4):** the station asks its operator; on Yes it answers `CALLER HFC NET:OFF` (no heard list). Receivers mark it Network OFF.
* **Find through JS8Call (2.0.4):** the 45 s wait for HC31 answers starts when JS8Call has finished transmitting the HC30 (its RIG.PTT goes on, then off), at most 75 s after it was queued.
* **White list:** a checkbox, off by default (2.0.4: importing a roster no longer turns it on). With *roster*, connects, relays, Get file and pickups from stations not allowed are ignored (no transmission). Roll call, HFC?, Call Out and Find are always open.
* **Storage:** Outbox, Forward box, Archive and D2D list in `state/outbox.json`; links per band in `state/network.json` (wall-clock times), written atomically.
* **New data formats** (preamble patterns 15 and 16): HF1D (16-MFSK r1/2, 1x98) and HF2D (8-MFSK r1/2, 1x98) carry DATA/FDATA so light listeners can skip decoding them.
* **Quieter net:** at most 5 data retries and 4 connect tries; 1 extra roll-call round; Get file offers stop at 2; a Network ON station stops its Find answer after hearing 2 others.

## 8a. File fill: two stations send one file at once

* **Request (1.9.11):** a station sends FREQ with a file name and up to 6 codes naming the stations it hears best right now (fresh Stations heard, best SNR first, -8 dB or better; code = 16-bit callsign hash in 4 hex digits, as in the roll-call reports). The list is cut so the request still fits the short 48-byte block (about 8 s). No roster is needed: the list comes from what this station hears.
* **Offers, one at a time (the requester calls each turn):** the station named first offers right after the FREQ ends; then the requester calls each next turn with FNEXT (header only, about 1.5 s). A holder offers (FHAVE, short form, fits 24 bytes: about 4.8 s) 0.4 s after its turn is called. A named station that doesn't have the file stays quiet; after 2 s of nothing the requester calls the next turn.
* **Open turns** for holders the requester didn't name (or every holder, if it named nobody): 4 turns; a holder answers only in turn `hash(call + query id) mod 4`. If an open turn is heard busy but no offer decodes (a collision), the requester calls two extra turns at once; only the stations that offered in the turn that collided answer, split between the two by another bit of the same hash (up to two splits).
* **Choice:** as soon as the requester has one offer per channel it uses (2, or 4 with channels 3-4) it stops calling turns. It takes the version (size + SHA-1) most stations offered and the holders it hears best. A holder that hears the FILL stops waiting for its turn.
* **Fill rounds:** the requester sends FILL, naming each holder with a level and the block numbers to send (blocks are 93 bytes of the file; ranges like `0-3 7`). 0.6 s after FILL ends, holder 1 sends FDATA on the normal channel (1250–1750 Hz) and holder 2 sends FDATA on the second channel (600–1100 Hz) **at the same time**; `aux` = holder number, session id = the fill's id. The requester listens on both channels (the second through a Hilbert-transformer frequency shift), records every block whose CRC is good, adjusts each holder's level like the ARQ, and sends the next FILL with the missing blocks. A FILL goes at the weaker holder's level (at most HF3) so both hear it.
* A holder that misses 3 rounds is dropped; the other continues alone. With only one holder, everything goes on the normal channel.
* **End:** when every block is in and the SHA-1 matches, the requester saves the file and sends `FILL …|DONE`.
* **Rules:** each holder sends one 500 Hz signal; the second channel's RF range (dial + 600 to dial + 1100 Hz) is checked against the data segments like any other transmission.

## 8e. OFDM peaks (2.0.1)
HF4-HF8 send 16 carriers at once, so their peaks run well above their average. From 2.0.1 every OFDM frame is lightly clipped and filtered back into its 500 Hz channel twice (to about 10 dB peak-to-average, from about 12), and its peak is set to the Tune tone's peak. Before, the peaks ran 3 dB above the tone and were hard-clipped in software. The clipping is kept light so the receiver's SNR reading still lets a clean link climb to HF8. A TX drive set with Tune (or Auto ALC adjust) at ALC 0 therefore also keeps the OFDM levels out of the ALC. The filtering leaves nothing outside the channel.

## 8f. Taking turns with the Arbiter (2.0.1, optional)
For stations that run several programs on one radio. Off by default (Settings > Arbiter). When on, HF Courier listens for XML-RPC on 127.0.0.1 (port 7390 by default) and offers two calls:
* `ask_state(lease_ms)` returns `{state: "TX" or "RX", waiting: id, granted: id, who: "HF Courier CALL"}`. `waiting` is the id (a whole number, 0 = none) of a key-up HF Courier is holding for a go. Each call renews the lease for `lease_ms`.
* `grant(id)` clears that key-up; only then does HF Courier key the radio.
While the lease is alive, every key-up of HF Courier's own modem waits for `grant`: messages, files, ACKs, block fills, check-ins, HFC? answers, Call Outs, station ID, Tune and Auto ALC adjust. Commands HF Courier sends through JS8Call are not asked for here (JS8Call asks for its own transmissions). A key-up waits at most 2 s during a running link (so the link doesn't time out) and 1.5 s in EMERGENCY; anything the operator started waits for the go, with a **Send now** button. When the polls stop, the lease runs out and HF Courier transmits as usual. The Arbiter never keys or blocks the radio.

## 9. Station identification (97.119)

* The callsign is sent in CONREQ, CONACK, DISC, DISCACK, ROLLCALL, ROLLACK, UNPROTO, FIND, FOUND and check-in frames.
* During a connection, an ID frame is added to a transmission at the interval the operator set (default 10 minutes, sent 30 s early; 0 = off).
* At the end of a link, the station sends an ID frame if the operator kept "Station ID at the end of a link" on (default).

## 10. Operating rules built into the software

* **Band segments:** unless the whole signal lies in a data segment for the operator's license class and the radio is in USB / DATA-U, a reminder shows before sending (Send anyway / Cancel; 2.0.8). Send anyway holds until the dial moves 500 Hz or more. It is kept in memory only.
* **Automatic control (97.221):** the software never decides whether the control operator is present. What the station does on its own (relaying with Network ON, answering roll calls and HFC?, auto-replies, the optional Call Out timer) is set by the operator, who is responsible for automatic-control rules. Bandwidth is 500 Hz.
* **No encryption (97.113(a)(4)):** the protocol itself only uses public zlib compression and never encrypts. Message and attachment content is the operator's responsibility. The software does not inspect it.
* **EMERGENCY (operator invoked):** first in line: 0.3-0.8 s after the channel clears instead of taking turns. It doesn't lift anything else (2.0.8). Until the operator ends it, or 15-120 min; never across a restart. Kept in memory only: nothing is logged or saved. ID is unchanged.
* **Listen before talk:** a station waits for a clear channel plus a random 1–4 s before starting a transmission of its own.
