# HFLink protocol specification

Version: HFLink 1.9.3-dev. This document, together with the source code `hflink.py`, is the public documentation of the HFLink technique, as required for amateur data emissions by FCC 47 CFR 97.309(a)(4). Nothing in the protocol is secret or proprietary.

## 1. Signal

* Upper sideband. Audio 1250–1750 Hz (centre 1500 Hz). Occupied bandwidth 500 Hz, well within the 2.8 kHz HF data limit, and also within the 500 Hz limit of 97.221(c) for automatically controlled stations.
* Internal sample rate: 8000 Hz.
* Frames start with a preamble and a header, followed by an optional payload. Several frames can be sent in one transmission, separated by 40 ms of silence.

## 2. Preamble (sync)

14 symbols of 7-tone FSK, 62.5 baud (128 samples each), tone spacing 62.5 Hz. Tone *t* (0–6) is at 1500 + (t − 3)·62.5 Hz. The tone sequence is the 7×7 Costas array `3 1 4 0 6 5 2`, sent twice. Receivers use it for frame detection, timing, and frequency offset (±47 Hz coarse, then refined from the phase drift).

## 3. Header

9 bytes, Reed-Solomon RS(18,9) over GF(256), then sent as 8-MFSK at 62.5 baud (tones 1281.25 + k·62.5 Hz, Gray coded, 3 bits per symbol, 48 symbols).

| Byte | Field |
|---|---|
| 0 | frame type (see §6) |
| 1 | high nibble: speed level 1–8; low nibble: flags (1 = another frame follows in this transmission, 2 = last part of a message (legacy), 4 = sender has more data) |
| 2 | session id (0 = not part of a connection) |
| 3 | sequence number |
| 4–5 | payload length in bytes (big-endian). In ACK frames, bytes 4–5 and 6 together hold a 24-bit bitmap of the chunks received |
| 6 | auxiliary (unused, 0) |
| 7–8 | CRC-16/CCITT (init 0xFFFF) over bytes 0–6 |

## 4. Payload modulation (speed levels)

| Level | Modulation | FEC |
|---|---|---|
| SL1 | 16-MFSK, 31.25 baud, spacing 31.25 Hz | Reed-Solomon, parity = 1.0 × data |
| SL2 | 8-MFSK, 62.5 baud | Reed-Solomon, parity 0.75 × data |
| SL3 | 4-MFSK, 125 baud | Reed-Solomon, parity 0.5 × data |
| SL4 | OFDM, QPSK | convolutional, rate 1/2 |
| SL5 | OFDM, QPSK | rate 3/4 |
| SL6 | OFDM, 16QAM | rate 1/2 |
| SL7 | OFDM, 16QAM | rate 3/4 |
| SL8 | OFDM, 64QAM | rate 3/4 |

**MFSK levels (SL1–SL3):** tones are `1250 + spacing·(k + 0.5)` Hz, continuous phase, Gray coded. The payload plus a CRC-32 (zlib) is split into RS blocks of at most ⌊254/(1+r)⌋ data bytes. Each block gets max(8, ⌈k·r⌉) parity bytes, and the blocks are byte-interleaved.

**OFDM levels (SL4–SL8):**
* 16 subcarriers: FFT bins 41–56 of a 256-point FFT at 8 kHz, i.e. 1281.25–1750 Hz, 31.25 Hz apart.
* Cyclic prefix 32 samples; symbol length 288 samples (36 ms).
* A known QPSK pilot symbol starts the frame and follows every 8 data symbols; one more pilot ends the frame. Pilot phases: π/4 + π/2·[0,2,1,3,3,0,2,1,1,3,0,2,2,1,3,0].
* Coherent detection with pilot interpolation. QAM uses Gray mapping per axis.
* FEC: convolutional code K=7, generators 133/171 (octal), 6 tail bits. Puncturing: rate 2/3 = [11/10], rate 3/4 = [110/101]. The receiver uses soft-decision Viterbi decoding.
* The coded bits are interleaved over the whole frame by a pseudo-random permutation from numpy `default_rng(n).permutation(n)`, where n is the number of coded bits. Fill bits use `default_rng(7)`.
* The payload is divided into 98-byte chunks, each followed by its own CRC-16/CCITT.

## 5. Data chunks and selective-repeat ARQ

Each DATA payload carries one chunk (MFSK levels) or up to 24 chunks of 98 bytes (OFDM levels). Chunk layout:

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

## 6. Frame types

| Type | Name | Payload (UTF-8 unless noted) |
|---|---|---|
| 2 | ROLLCALL | `NCS|open_positions|CALL1,CALL2,…|text` |
| 3 | CONREQ | `FROM>TO` |
| 4 | CONACK | `FROM>TO` |
| 5 | DATA | chunks (§5) |
| 6 | ACK | none (bitmap in the header) |
| 7 | NAK | none |
| 8 | DISC | `FROM>TO` |
| 9 | DISCACK | `FROM>TO` |
| 10 | ID | `CALL|ID` |
| 11 | UNPROTO | `FROM>TO|text` (broadcast message) |
| 13 | ROLLACK | `NCS|CALL1,CALL2,…` (stations logged) |
| 14 | FIND | `ORIG|TARGET|query id|hops left|RELAY:snr,…` |
| 15 | FOUND | `FROM|TO|ORIG|TARGET|query id|RELAY:snr,…|target snr` |

## 7. Roll call check-ins (narrow parallel channels)

* After a ROLLCALL ends, check-ins are sent in groups of 7, at the same time, on 7 channels 70 Hz apart: channel k has tone 0 at 1500 + (k − 3)·70 − 27.34 Hz.
* Roster position p uses group ⌊p/7⌋ and channel p mod 7. Groups are 11.4 s + 1.6 s apart, timed from the end of the ROLLCALL frame, so no clock synchronization is used. Stations not on the roster pick a random free position.
* Each check-in: 8-FSK, 7.8125 baud, tone spacing 7.8125 Hz (62.5 Hz wide), Costas sync (7 symbols) at the start and at the end, 75 data symbols.
* Data: callsign (10 chars) + status (8 chars), packed base-40 (alphabet ` 0-9A-Z/.-`) into 12 bytes, + CRC-16, + RS(28,14). Each station shifts its tones by the frequency offset it measured on the ROLLCALL, so that it lands on the net control station's channels.

### 7a. HFL? answers, Call Out and the report signal

* A ROLLCALL payload has a 5th field of comma-separated flags: `S` = HFL? (every station also sends a report after its check-in); `Gnnnnn` = milliseconds from the end of the ROLLCALL frame to the start of group 1. Net control starts the ROLLCALL on a 15 s JS8 period of its own clock and chooses G so group 1 starts on the next period; groups are 15 s (one JS8 period). Receivers count from the received frame plus G, so their clocks don't matter.
* With `S`, after the last check-in group the same number of groups follows again. Each station sends its report on the **same group and channel** as its own check-in, with the same frequency correction.
* **Report signal:** identical to a check-in (8-FSK, RS(28,14), CRC-16). The 12 data bytes hold a number V at or above 40^18, which check-ins never use. V − 40^18 = `1` (marker, bit 91) · reporter hash (16 bits) · 3 × entry (25 bits). Entry = heard-station hash (16 bits) · SNR code (5 bits: SNR = 2·code − 30 dB) · age code (4 bits). Age codes 0–15 mean heard less than 1, 2, 5, 10, 15, 20, 30, 45, 60, 90, 120, 180, 240, 360, 720 minutes ago, or longer (15). An all-zero entry is empty. (1.9.x reports without the marker: reporter hash · 3 × (hash 16 + SNR+30 6 bits); still decoded.)
* **Entries:** the last 3 HFLink stations the reporter heard on this band (most recent first), not counting the station that asked.
* **Call Out:** two narrow signals sent at the same time on two random channels: a check-in with status `CO` (gives the caller's full callsign) and a report (its last 3 heard). It starts on a 15 s JS8 period if the operator kept JS8 timing on.
* **Always listening:** besides roll-call windows, every station decodes the last 17 s of audio every 4 s, so Call Outs and roll calls whose start it missed are heard at any time. Decoding never depends on clock timing. A station that hears check-ins or reports of a roll call whose ROLLCALL frame it didn't hear sends a Call Out once that activity has been quiet for 30 s (at most once per 5 min).
* Callsign hash: `CRC-32(callsign in upper case) & 0xFFFF`, with 0 replaced by 1. Receivers match hashes against every callsign they know (roster, roll-call list, stations heard, links). A hash that is unknown or ambiguous is ignored.
* **Decoding:** after decoding all signals it finds, the receiver subtracts each one (least-squares fit of the known tone, amplitude and phase, per symbol) and decodes the remainder again, so a weak signal next to a much stronger one is found.
* SNR measurement (for check-ins and reports): after decoding, the receiver rebuilds the tones that were sent and refines timing (to 2 samples) and frequency (parabolic peak, ±1.5 Hz). It then measures Hann-windowed power in each of the 8 tone bins per symbol. Signal = mean power of the sent tone. Noise = median power of tone bins at least 2 tones away, divided by ln 2. SNR(2500 Hz) = 4.8 × Ps / (1024 × Pn).

### 7b. HFLink commands over JS8Call

When JS8Call is running, HFLink sends these as ordinary JS8 messages through JS8Call's TCP API (`TX.SEND_MESSAGE`) and reads every directed message JS8Call decodes (`RX.DIRECTED`). JS8Call does its own transmitting and timing. `GROUP` is the operator's setting, `@HFLINK` by default. SNR is in dB (2500 Hz), times are UTC `HHMM`.

| Message | Sent by | Meaning |
|---|---|---|
| `GROUP HFL?` | anyone | HFLink stations: who are you hearing? |
| `CALLER HFL C1 S1 T1 C2 S2 T2 C3 S3 T3` | every HFLink station that heard the HFL?, after 0–3 periods at random | the last 3 HFLink stations heard |
| `GROUP HL20 C1 S1 T1 ...` | Call Out | I'm here; the last 3 HFLink stations I heard |
| `GROUP HL30 TARGET` | Find | who can reach TARGET? |
| `CALLER HL31 TARGET [H1 S1 H2 S2 ...]` | the target (no hops, within 1 period) or a station with a measured path (hops H with the SNR of each hop, ending at TARGET; after 1–4 periods, strongest path first) | path offer |
| `CALL HL40 FREQ` | Meet me on... | meet me on HFLink at FREQ MHz |
| `CALL HL41` | answer to HL40 | OK, going there |

* Only stations that send these commands are HFLink stations. Other JS8 traffic is ignored and never enters Stations heard or the routing map.
* A station that hears `HFL` answers to a caller whose `HFL?` it didn't hear sends `HL20` once the answers have been quiet for 45 s.
* A station that hears an `HL31` for the same caller and target that is at least as good as the one it was about to send drops its own.
* Without JS8Call the same functions use HFLink's own frames: HFL? = ROLLCALL with `S`; HL20 = Call Out (7a); HL30/HL31 = FIND/FOUND (8); HL40/HL41 = UNPROTO text `HL40 FREQ` / `HL41`.

## 8. Network (relay) operation

* All routing information is kept **per band** (from the dial frequency): Stations heard, links, routes and failed hops on one band say nothing about another.
* **FIND** is answered, never passed on blindly:
  * The **target** answers with FOUND 0.3–1.5 s after the FIND, and repeats the same FOUND once 12–14 s later.
  * A station with **Network ON** answers only if it has a **measured path** to the target on this band, from its own Stations heard and links: direct, or through known stations, with every hop −6 dB or better. Its FOUND carries the whole path: itself (with the SNR it hears the searcher at, from Stations heard) and every hop to the target with its SNR. It waits 6 s (the target's window) plus up to 10 s (shorter for faster paths) plus 0–1 s random. If it hears another FOUND for the same search whose estimated delivery time is no more than 5 % worse than its own, it doesn't send.
  * Stations without a measured path **don't transmit**.
* The originator waits 20 s after the first FOUND (up to 45 s in total), then chooses the path with the shortest estimated delivery time for the waiting messages: for each hop, size × 8 / est_bps(SNR) + 20 s link setup. For the first hop it uses its own Stations heard value when it has one. With no answer it searches once more, then reports that no station had a path.
* Hop SNR: each hop uses the weaker of its two directions, but a direction measured more than 10 minutes before the other is ignored. A hop measured in only one direction counts 3 dB weaker. Hops below −9 dB are never used. A decoded CONACK, DATA or ACK refreshes both directions (the link works both ways). A hop that didn't answer a full connect attempt is avoided for 30 minutes.
* A destination heard directly within 2 h, with a hop SNR of +3 dB or better, is connected to directly without a FIND.
* Paths known without a search (heard stations, HFL? answers, Call Outs, earlier answers) are used directly only if every hop is +3 dB or better. Otherwise a FIND is sent first, and the known path competes with the answers. It is used as the fallback if no answer comes.
* **Store-and-forward:** routed messages (`R`) are delivered over normal ARQ links, one hop at a time. Each relay stores the message, then connects to the next hop.

## 9. Station identification (97.119)

* The callsign is sent in CONREQ, CONACK, DISC, DISCACK, ROLLCALL, ROLLACK, UNPROTO, FIND, FOUND and check-in frames.
* During a connection, an ID frame is added to a transmission at the interval the operator set (default 10 minutes, sent 30 s early; 0 = off).
* At the end of a link, the station sends an ID frame if the operator kept "Station ID at the end of a link" on (default).

## 10. Operating rules built into the software

* **Band segments:** transmission is blocked unless the whole signal (dial + 1250 to 1750 Hz) lies in a US RTTY/data segment for the operator's license class (97.305), and the radio is in USB / DATA-U. The dial frequency is read from flrig. If it can't be read, the default is not to transmit.
* **Automatic control (97.221):** the software never decides whether the control operator is present. What the station does on its own (relaying with Network ON, answering roll calls and HFL?, auto-replies, the optional Call Out timer) is set by the operator, who is responsible for automatic-control rules. Bandwidth is 500 Hz.
* **No encryption (97.113(a)(4)):** the protocol itself only uses public zlib compression and never encrypts. Message and attachment content is the operator's responsibility. The software does not inspect it.
* **Emergency override (operator invoked):** lifts the segment and license-class limits for a set time (15–120 min) or until the operator ends it, never across a restart of the program, only after the operator chooses the provision relied on (FCC 97.403 safety of life/property, 97.405 distress, MARS authority, or a foreign equivalent such as ITU RR No. 4.9) and confirms. Every transmission is logged. ID is unchanged.
* **Listen before talk:** a station waits for a clear channel plus a random 1–4 s before starting a transmission of its own.
