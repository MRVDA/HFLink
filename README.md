# HF Courier: HF emcomm file-sharing network

*HF Courier was called HFLink up to version 1.9.17. Same program, new name: see "Coming from HFLink" below.*

HF Courier is a free, open sound-card data mode with ARQ (automatic repeat request) for HF SSB. It runs on Windows, Linux and macOS, and it keys your radio through **flrig**.

* **Signal:** 500 Hz wide. From 1.9.7 HF Courier has four channels inside 300–2700 Hz, so older radios with a 2.4 kHz filter hear all of them: **1** 350–850 (600 Hz), **2** 950–1450 (1200 Hz, the main/calling channel), **3** 1550–2050 (1800 Hz) and **4** 2150–2650 (2400 Hz). Channels 1–2 are always on; 3–4 (the JS8 area) only with the **Ch 3-4** button. Set the radio to USB-D/DATA. *1.9.7 is not compatible on the air with 1.9.6 or older (main channel moved from 1500 to 1200 Hz): update every station.*
* **Speed levels HF1–HF8:** eight levels that adapt on their own. Speeds below were measured in simulation with full ARQ (connect, ACKs, turnarounds and resends included), with **HF fading** (two-path Watterson channel) as well as clean noise:

| Level | Modulation | Used from (SNR, 2500 Hz) |
|---|---|---|
| HF1 | 16-MFSK, 31 baud, rate 1/2 | always (works to about −8 dB) |
| HF2 | 8-MFSK, 62 baud, rate 1/2 | −1 dB |
| HF3 | 8-MFSK, 62 baud, rate 3/4 | +3 dB |
| HF4 | 16-carrier OFDM, QPSK, rate 1/2 | +8 dB |
| HF5 | 16-carrier OFDM, QPSK, rate 3/4 | +12 dB |
| HF6 | 16-carrier OFDM, 16QAM, rate 1/2 | +15 dB |
| HF7 | 16-carrier OFDM, 16QAM, rate 3/4 | +19 dB |
| HF8 | 16-carrier OFDM, 64QAM, rate 3/4 | +24 dB |

  | SNR | Clean | Good fading | Moderate | Poor |
  |---|---|---|---|---|
  | −5 dB | 42 bps | 23 | 27 | 37 |
  | 0 dB | 52 | 43 | 52 | 52 |
  | +5 dB | 99 | 97 | 94 | 91 |
  | +10 dB | 221 | 182 | 225 | 222 |
  | +20 dB | 637 | 514 | 596 | 499 |

  2 KB at −5 dB takes about 6½ minutes on a clean channel and 7–12 minutes with fading. (1.9.4 couldn't finish at −5 dB with any fading.)
* **Error correction:** every frame is one block with a K=7 convolutional code and soft-decision Viterbi decoding, spread over the whole frame, header included, so a short fade can't take out the header. The preamble's tone pattern tells the receiver which kind of frame follows. A frame that fails is kept and combined with its repeat. Every 98-byte chunk carries its own CRC, so nothing damaged is ever shown or saved.
* **ARQ with selective repeat:** each ACK lists which chunks of a frame arrived, so only the damaged chunks are sent again. The starting speed is set from the SNR of the connect exchange. The speed climbs after clean frames and drops when chunks are lost.
* **Features (emcomm only, no CQ):** network relaying with Find (SNR-based path choice), group roster CSV import, Roll Call with assigned check-in slots, broadcast (unconnected) messages to a call or ALL, connected chat, file transfer (files are compressed automatically), and an automatic station ID every 10 minutes and on connect and disconnect.
* **Waterfall:** dark theme, 300–2700 Hz, with the channel edges marked: orange = channel 2 (main), blue = channel 1, green = channels 3–4 when on.

HF Courier only talks to other HF Courier stations (and to JS8Call users through its published JS8 commands). The full protocol is in `PROTOCOL.md` and `hfcourier.py`, so it is publicly documented as FCC 97.309 requires.

## Coming from HFLink

1. Download **HFCourier-2.0.0-dev.zip** and unzip it to a new folder, for example `C:\HFCourier`.
2. Run **Install** once (it makes the new **HF Courier** desktop shortcut).
3. Start HF Courier. The first time, it copies your HFLink settings, so your callsign, frequencies and roster stay as they were. Received files stay where they were.
4. After that you can delete the old HFLink folder and its desktop shortcut.

On the air the roll call is now **HFC?** and the commands are **HC20–HC51**. HF Courier still understands the old **HFL?** and **HL..** words from stations that haven't updated yet, but it only sends the new ones, so every station should update.

## Install (double-click)
Unzip the folder anywhere (for example `C:\HFCourier`), then:

| System | Install once | Start HF Courier |
|---|---|---|
| **Windows** | double-click **Install (Windows).bat** | double-click **Start HF Courier (Windows).bat** |
| **Linux** (Mint, Ubuntu…) | double-click **install_linux.sh** → *Run in Terminal* | applications menu → HF Courier, or double-click **start_hfcourier.sh** |
| **macOS** | double-click **Install (Mac).command** | double-click **Start HF Courier (Mac).command** |

* **Windows:** the installer finds Python 3.11 (or installs it with winget if it's missing), then installs the packages HF Courier needs.
* **Linux:** the installer adds Python, tkinter and the audio library with your package manager (it asks for your password). It puts the packages in a private `.venv` folder inside the HF Courier folder, adds you to the `dialout` group for serial PTT, and creates a menu entry. At the end it asks if you'd like a shortcut on the desktop.
* **Linux firewall:** if you turned the firewall on (Linux Mint ships with it off), LAN test stations can't hear each other until you run `sudo ufw allow 47011/udp`.
* **Older processors** (no SSE4.2, many PCs from before about 2011): the installers put in versions of NumPy and SciPy that work on them. If you see "Illegal instruction" from an install made before 2.0.7, run the installer again.
* **macOS:** install Python from python.org first if you don't have it (the installer opens the page). If macOS says the file "can't be opened", right-click it and choose **Open**. Allow microphone access the first time HF Courier runs.

If an installer reports an error, the window stays open so you can read or copy the message.

## FCC compliance (Part 97)
HF Courier reminds; it doesn't enforce. The operator is responsible for the station (97.103, 97.105).

| Rule | What HF Courier does |
|---|---|
| Bandwidth (97.307: 2.8 kHz max for HF data) | Each HF Courier signal is 500 Hz wide, on one of four channels inside 300–2700 Hz audio (centres 600, 1200, 1800, 2400 Hz; 1200 is the main/calling channel). |
| Data segments (97.305) | Before every transmission, HF Courier reads the dial frequency from flrig and checks that the whole signal falls inside the RTTY/data segment for your **license class** (set it in Settings). Outside it, in LSB, or when flrig can't report the frequency, a friendly reminder shows first: **Send anyway / Cancel** (2.0.8). |
| Automatic control (97.221) | HF Courier never guesses whether you're at the station (you may be at another computer running another radio). What it does on its own is set by you: with **Network OFF** nothing is sent unless you press something (HF Courier asks with a pop-up); with **Network ON** it answers roll calls, HFC? and searches, relays and delivers by itself. Automatic-control rules are the operator's responsibility. The automatic-control segments are 3.585–3.600, 7.100–7.105, 10.140–10.150, 14.0950–14.0995, 14.1005–14.112, 18.105–18.110, 21.090–21.100, 24.925–24.930, 28.120–28.189 MHz, and 6 m and up. |
| Station ID (97.119) | The callsign goes out in every connect, disconnect, roll call, check-in, broadcast, Find, HFC? and Call Out frame. The separate ID is your choice in Settings: every 10 minutes by default (any interval, or off) and at the end of a link (on or off). |
| No encryption (97.113(a)(4)) | HF Courier only uses public compression (zlib) and never encrypts anything itself. **What you send is your responsibility:** HF Courier does not inspect or block files, so don't send encrypted content. |
| Publicly documented technique (97.309(a)(4)) | **PROTOCOL.md** describes every frame, code and timing. The full source code is included. |
| Interference (97.101(d)) | Listens before transmitting, and stays off the air during other stations' roll calls. |
| Relaying (97.219, 97.115) | Relays carry traffic between licensed stations. As with any message-forwarding system, the first forwarding station's operator is accountable for what it accepts. |

## Canadian operators (ISED: Radiocommunication Regulations, RBR-4)
In **Settings > Country rules**, choose **Canada**, then your qualification under **Licence class / qualification**. HF Courier then checks and cites Canadian rules instead of FCC rules. The radio protocol is identical in every country, so US and Canadian stations work together exactly the same way. **Settings > Rules...** shows the rules for the chosen country and what HF Courier does about each one.

| Rule | What HF Courier does |
|---|---|
| Bands and bandwidth (RBR-4 Schedule I) | Canada has **no legal data sub-bands**: data may be used anywhere in an amateur band, within the band's maximum bandwidth. HF Courier checks that the whole 500 Hz signal is inside a Canadian band (160–10 m, the 60 m channels and 5.3515–5.3665 MHz, 6 m, 2 m). It also checks the bandwidth limit, which our signal is far under (the tightest is 1 kHz on 30 m). Please still follow the voluntary RAC band plan for digital modes. |
| Qualification below 30 MHz | **Basic only** may not transmit below 30 MHz: the reminder shows. Basic with Honours, Basic + Morse, and Basic + Advanced have all HF bands. |
| Station ID (RBR-4) | Canada requires ID at the start and end of each exchange and at least every 30 minutes. HF Courier's ID (in every frame type and every 10 minutes) meets both countries' rules. |
| Unattended / relaying (RBR-4 s.11) | Canada has no FCC-style automatic-control segments. Automatic retransmission below 29.5 MHz is allowed only for signals from stations whose operators are qualified for HF, which every HF station on the network is. What your station does on its own is set by **Network ON/OFF**, the same as for US stations. |
| Codes and ciphers (Regs s.47) | Only codes that are not secret. HF Courier's codes are all published in PROTOCOL.md. What you send is your responsibility. |
| Emergency (Regs s.48) | Emergency messages for a person, government or relief organization may be passed between amateur stations. This permits the traffic; it doesn't extend the bands. |
| US–Canada traffic | Third-party traffic between the US and Canada is permitted. Each station checks its own country's rules before it transmits. |

**EMERGENCY (2.0.8).** The red **EMERGENCY** button puts your station first in line to transmit. It still waits for whoever is sending now to finish. Pick how long (until you end it, or 15-120 minutes) and press **Go**. A red banner shows while it's on; **END EMERGENCY** ends it, and so does restarting HF Courier. While it's on, stations not on your white list can reach you too. **Nothing about it is written to any file**: not to a log, not to the settings file, not to a problem report. It no longer has anything to do with band limits: see the reminder below.

**For unattended relay stations:** if you leave a station relaying while you're away, put the dial inside an automatic-control segment. For example, an 80 m dial at 3.585 MHz puts the signal at 3.5863–3.5868 MHz.

## Prompts instead of silent waits
HF Courier never just sits there without telling you why:
* **Friendly reminder** (outside your band privileges, wrong mode, frequency unknown): **Send anyway** or **Cancel**. After Send anyway it stays quiet until you change frequency (2.0.8).
* **Channel busy for 60 s** while your traffic waits: **Transmit anyway** or **Keep waiting**.
* **Network OFF** and HF Courier would otherwise send something by itself: **Send now? / Check in? / Resume?** (see New in 1.9.9).
* **Roll call in progress**: a note that your traffic will go out when it ends.

## Outbox, held traffic and the Forward box
The **Outbox** button (bottom bar) shows every message that is queued, being searched for, being sent, or **held**. Each message has a 4-character **queue ID** (e.g. `7KQ9`) that stays with it through every relay.

* A message that can't be delivered now is **held**, not dropped. Your Call Outs then tell the net you hold traffic for that station (`TW:` note). If a Network ON station that can reach it hears that, it offers to carry it (the "missing link"), and you hand it over. If the destination itself comes back on the air, it asks you for it (pickup).
* When a held message is delivered by anyone, the station that delivered it says so in its next Call Out (`D2D` note, e.g. `7KQ9 D2D W7XYZ`). Every station holding a copy of that message moves it to its **Archive**, so it's never sent twice.
* **Forward box** (red count on the bottom bar): traffic other stations sent through you that is waiting. With **Network OFF** nothing goes on by itself: click **Forward** (or Forward all) when you want to help. With **Network ON** your station forwards automatically - you're volunteering to the net until you turn Network off. The Forward box window also has the **Archive** (delivered, handed on, or expired) and a **Get my traffic** button when a station says it holds traffic for you.
* Held traffic is kept 24 hours by default (Settings > Network > Keep held traffic for; 0 = until delivered). The Outbox, Forward box, Archive and what your station knows about the net are saved on disk (HF Courier/state), so a crash, a restart or a Settings change loses nothing.

## Who can use your station (white list)
Settings > Network > **White list** checkbox, off by default. Off: any HF Courier station can connect, relay through you, use Get file and pick up its traffic. On: only stations on your imported roster plus the callsigns in *White list: also allow these callsigns*; others are ignored quietly (written in the log only). Importing a roster never turns it on by itself (2.0.4; before, the "auto" setting did). Roll calls, HFC?, Call Outs and Find stay open to everyone. EMERGENCY lets everyone in.

## JS8Call relay for short texts
When JS8Call is connected and a text of 200 characters or less needs relays, HF Courier opens **JS8 relay**: pick up to 3 relays from dropdowns of the HF Courier stations heard (SNR and age). Each next list shows only the stations the previous relay reported hearing, HF Courier suggests a chain, and the path is shown before you send. It goes out as JS8Call's own relay (`R1>R2>DEST>text`); HF Courier shows DELIVERED when the destination's ACK comes back. Longer messages and anything with attachments go through the HF Courier network. The **JS8 relay...** button opens it any time.

## LAN test mode warning
When **Audio goes to** is *LAN test*, HF Courier asks at startup whether to switch to Radio, and shows an orange **LAN TEST MODE - NOT ON THE AIR** banner the whole time.

## Updating (development versions)
Each release is a zip with its version in the name, e.g. `HF Courier-1.4.0-dev.zip`. **Install it over your current copy. Don't delete anything.** Your settings, roster and received files are stored in your user folder (`.hfcourier.json` and `HF Courier\received`), not in the program folder, so updates never touch them.

* **The Updates button (2.0.8)** on the main window looks for a newer version on GitHub. If there is one, it asks: *HF Courier 2.0.9 is available. You have 2.0.8. Install it now and restart?* **Yes** downloads it, checks it, installs it and restarts HF Courier, after any link or file under way is done. **No** changes nothing.
* **It also checks by itself** a minute after starting and then every 8 hours, never while you're linked or sending. If it finds one, the button changes to **Update available** and the log says so; nothing installs until you press it and say Yes. Turn this off in Settings > Station > *Check for updates every 8 hours*. It uses the internet only, never the radio, and sends nothing about your station.
* **Going back:** the version you had is kept as a zip in `HFCourier/previous_versions` (the last three). Install it with *Install from a zip...*.
* **No internet:** **Settings → Install from a zip...**, then pick the zip you want. HF Courier shows both version numbers (and says so if you picked an older one), updates its files and restarts itself.
* **Double-click:** close HF Courier, then run **Apply update (Windows).bat** (Mac: **Apply update (Mac).command**, Linux: **apply_update.sh**). It lists every `HFCourier*.zip` in your Downloads folder by version number, marks the one installed, and installs **the one you choose**. Choosing an older version asks first. This works even if HF Courier won't start.
* The version is shown in the window title. **CHANGELOG.txt** lists what changed.

## LAN test mode (test between PCs without radios)
**Settings → Audio goes to → LAN test (no radio)** on each PC, then Save. HF Courier sends its transmit audio over your home network instead of to the radio. Every other HF Courier in LAN test mode on the network hears it, so you can test connecting, messages, attachments, roll call and relaying with 2 or more PCs. **No radio is keyed.**

* **Noise (SNR dB):** adds band noise so you can watch the speed levels change. Try 20 (strong), 8 (typical), 0 or −5 (weak). Leave it blank for no noise.
* **Send to IPs:** leave it blank: HF Courier finds the other HF Courier PCs on your network and sends straight to them. Or list the other PC's IP, e.g. `192.168.1.50`, if they don't find each other (some routers block broadcasts).
* **Wi-Fi works**, but a cable is steadier. Use the same HF Courier version on every PC. The log says if packets were lost on the way.
* The first time, Windows asks whether Python may use the network. Click **Allow** (Private networks).
* Switch back with **Audio goes to → Radio (sound card)**.

## Virtual Net (band simulator with a US/Canada map)
New in 1.9.6: **Speed** (1x, 2x, 5x, 10x, Max) runs the virtual net faster than real time (it drops back to 1x while a real HF Courier window is on the air, and the speaker is off above 1x); a **Key-ups** counter shows how often radios keyed up and for how long (per station when selected; Reset count to start over); fading now has a steady part on good conditions (much less dropout on Good), and live HamQSL ratings move fading both ways. Blue waterfall lines mark the second channel (600-1100 Hz).
Double-click **Start Virtual Net** on one PC (PC1). It simulates an HF band with virtual operators on a map of the US and Canada. Real HF Courier PCs in **LAN test** mode join it automatically and appear on the map.

* **Add random stations** or **load a roster CSV** (uses each station's grid square). Drag stations to move them.
* **Selected station:** callsign, power, noise floor (S1–S9), check-in status, **Licence** (US class or Canadian qualification), Relay ON, Roll calls and Auto reply. A Canadian **Basic only** station listens but can't transmit on HF, so it can't check in or relay. That lets you test a mixed US/Canada network.
* **Live conditions (default):** pick **Live 80m**, **Live 40m** or **Live 20m** and the simulator follows the real bands: it reads the current day/night band ratings, K-index and solar flux from HamQSL.com (N0NBH's free solar data) every 30 minutes, picks day or night from your PC's clock (40 m nights in November–February use the winter-night shape), sets the band strength from the rating (Good +3 dB, Fair as is, Poor −8 dB) and makes the fading worse when the K-index is 3 or more. The log shows what it chose. If HamQSL can't be reached, it keeps the last conditions and tries again later.
* **Conditions:** or pick a band and time of day yourself: 80 m day/night, 40 m day/night/winter night, 20 m day/night. Each has its own shape (20 m: skip zone and long-haul by day, dead at night; 80 m at night and 40 m by day: regional; 40 m winter night: mediocre but national). **Custom** uses the band strength, loss per 1000 km, maximum range and skip zone numbers instead. Double-click a link to force its SNR, or set it to "none".
* **Warm up network:** gives every station a head start, as if it had been on the air a while: Stations heard filled in from the band model (heard 1–60 min ago), plus what its neighbours' HFC? answers would have told it. It runs automatically when the Virtual Net starts and when you change conditions.
* **Operate in HF Courier...** opens the full HF Courier program as the selected station, **simulation only**: its Settings have no sound card, PTT, flrig, serial port or JS8Call settings, it never starts or contacts flrig or JS8Call, and it shows "SIMULATION - NOT ON THE AIR". It can't key a radio even if its settings file says otherwise. Connect, messages with attachments, Find, HFC?, Call Out, Outbox, EMERGENCY, Network, roster and Settings, all on the simulated band. It starts warmed up: Stations heard filled in, and **every station on the map imported as the roster, with grid squares**. Each station keeps its own settings and received files in `HF Courier/virtual_net/stations/CALL`. Up to 6 windows at once; closing one makes the station virtual again. If the Virtual Net is closed first, the station is still saved as virtual.
* **Make virtual:** a station that belongs to an HF Courier window or real PC that's gone (grey dot, silent over 15 s) gets a **Make virtual** button: the simulator runs it again.
* **Map colors:** a legend on the map (tick **Legend**) explains them. Lines show the weaker direction of each link: **green** +10 dB or better (fast), **yellow** 0 to +10 dB (medium), **orange** −8 to 0 dB (slow; Find uses it), **red dashed** below −8 dB (marginal; Find skips it). Dots: **blue** virtual, **orange** HF Courier window or real PC, **grey** offline, **red** transmitting.
* **Give it a file... / Get file...:** put any file into the selected station's Received files, then have another station ask for it by name. Every virtual station has its own Received files (`HF Courier/virtual_net/stations/CALL/received`), so your own Received files aren't shared with the simulator.
* **Fading:** pick Off, Good (0.5 ms / 0.1 Hz), Moderate (1 ms / 0.5 Hz), Poor (2 ms / 1 Hz) or NVIS (2 ms / 2 Hz). Each link fades on its own, the same way in both directions, with two paths like a real HF channel. Choosing a band/time condition picks its typical fading (you can change it). Audio from a real HF Courier PC gets the signal-strength fading only.
* **Find in the log:** every station that hears a Find logs what it decided: answering (with its path), quiet (no path, or which hop was too weak), or cancelled because a better answer was heard.
* **Send test message** and **Start roll call from here** work from any virtual station. The log shows routes, relays, deliveries and the SNR reports the roll-call caller receives.
* **Power:** new stations get a random 25–45 W, a realistic digital-mode power. **All power 25–45 W** resets every virtual station. Band strength is the SNR a 35 W station gets.
* **Waterfall and speakers:** the strip under the map shows the waterfall of what the selected station hears (0–3000 Hz; orange lines mark HF Courier's main channel). Tick **Listen on speakers** to hear it. **Data 1200–1800** (default) works like a narrow data filter so HF Courier signals stand out; **Wide 200–3000** is the whole passband. The AGC works like a radio's: fast attack, slow release, and it doesn't pump the hiss up between transmissions. The label shows when there's nothing to hear (station offline) or the station is transmitting (receiver muted). Black rows mean that station was transmitting.
* The Virtual Net log is also saved to `HF Courier/virtual_net/logs/YYYY-MM-DD.txt`.
* 24 virtual stations use about 5% of a typical PC's CPU (40 maximum).

## PTT and radio control: through flrig, matched to your station
Like fldigi and other digital-mode programs, HF Courier keys every radio through **flrig**. **HF Courier adapts to the station as it is. You never need to change anything in flrig or in your other programs.**

* **First start:** HF Courier reads how your other digital programs are set up (**JS8Call, WSJT-X, fldigi**). It uses the same sound card, and the same PTT method if one of them keys by RTS/DTR on a serial port. The log tells you what it copied. If none of these programs are installed, it picks the radio's USB sound card (USB Audio CODEC, SignaLink, Digirig…) rather than the PC speakers.
* **PTT "auto"** (the default) keys through flrig. It also keys the same RTS/DTR line your other programs use, if they use one. That port is opened only while transmitting, so it doesn't lock out other programs. VOX/SignaLink interfaces key themselves from the audio.
* **flrig busy or not started:** HF Courier connects in the background and keeps retrying, so the program starts instantly. It starts flrig only if no copy of flrig is running at all, never a second copy, and every call to flrig has a time limit so a busy flrig can't freeze HF Courier.
* The status bar shows the frequency and mode from flrig. HF Courier warns if the radio isn't in USB / DATA-U.
* **Settings → Copy from my other programs** repeats the auto-match. **Check flrig / PTT** (also **Check flrig PTT (Windows).bat**) test-keys through flrig without audio and explains what to do if the radio doesn't key.

## Low power mode (slow PCs)
Click **Low power** (top right) on PCs that struggle, such as a laptop also running flrig and several other programs. It turns the waterfall off, uses simpler (square) buttons and panels in pop-up windows, updates the screen 5 times a second instead of 10, and asks flrig for the frequency every 5 seconds instead of 2. Everything on the air works normally: decoding, sending, relaying, roll calls and Network. For even less load: Settings > Channels > *Slower computer: listen on the main channel only*. (Low power is switched with its button only; it is no longer in the Settings tabs.)

## Radio panel
**Radio** (next to the Freq dropdown) opens a panel like flrig's: a big frequency readout you can tune by scrolling over a digit (or click a digit and use the arrow keys), a box to type a frequency, band buttons that jump to the first frequency on that band in your frequency table, the mode (with a warning if it isn't a data mode), and meters if your radio reports them through flrig (S-meter on receive; power, SWR and ALC on transmit). Meters are off in Low power and the LAN test. The frequency only ever changes when you scroll, type or click.

When a station you asked to **QSY TO ?** says OK, HF Courier asks *"QSY to ... now? Yes / No"* before it tunes your own radio.

## Tooltips
Rest the mouse on any main-window button for a moment and a small box says what it does, and whether it goes through JS8Call, how and why. Settings > Station > **Show tooltips** turns them off.

## flrig
* HF Courier talks to flrig at 127.0.0.1 port 12345 (flrig's defaults; change them in Settings if needed) and shows the dial frequency from flrig.
* Start flrig before HF Courier. If the log says "cannot reach flrig", flrig isn't running or its port is different (flrig **Config → Setup → Server**).

## HFC? roll call, Call Out and JS8Call
**HFC?** asks "which HF Courier stations are out there, and who do you hear?". Every HF Courier station that decodes it answers with **the last 3 HF Courier stations it heard, with their SNR and the time**. Every machine on frequency learns from all the answers, so the whole network knows who can reach whom.

* **With JS8Call running** (Settings: *Use JS8Call when it's running*; in JS8Call enable the TCP Server API under Settings > Reporting), the **HFC? Roll Call** button sends just `HFC?` through JS8Call. It goes to your JS8 group so JS8Call puts your callsign in front: `W7ABC: @MYNET HFC?`. (JS8Call adds the callsign only to addressed messages.) Add your groups in Settings > JS8Call > JS8 groups (separate with commas) and pick one from the group dropdown on the main window. HF Courier never uses @ALLCALL, and it only answers HFC?, Call Out and Find sent to a group on your list. Until you add a group, HFC?, Call Out and Find don't go out through JS8Call. HF Courier stations answer as ordinary JS8 messages, spread over the next minute, e.g. `W7MID: W7ABC HFC W7XYZ +08 1830 K7AAA -02 1822` (call, SNR, UTC time). JS8Call does the transmitting and timing. HF Courier reads JS8 signals anywhere on the waterfall; its own signals use the 600 and 1200 Hz channels (and 1800 / 2400 Hz only if you turn on Ch 3-4).
* **Without JS8Call**, the same button runs HF Courier's own roll call (below), with the same answers sent on the narrow channels.
* **Only HF Courier stations count.** Stations heard and the routing map only include stations that send HF Courier commands or HF Courier signals. Plain JS8 traffic is ignored, so every path HF Courier knows can carry HF Courier traffic.
* **Missed the HFC? itself?** A station that hears the answers but never heard the HFC? waits until they're over, then sends a **Call Out** so it's heard too (Settings: *Call Out after hearing a roll call I missed*).

**Call Out** is one short transmission: "I'm here, and these are the last 3 HF Courier stations I heard, with SNR and time". Everyone who decodes it logs you and learns your links. It goes through JS8Call as `HC20 ...` when JS8Call is running, otherwise as two narrow signals at once (your call + your heard list). It's sent:
* when you press **Call Out**,
* if you want, after you change frequency (HF Courier asks: *Ask to Call Out after a frequency change*),
* if you set a reminder (*Remind me to Call Out every ... min*: a chime and a "Call Out now / Skip" window),
* if you set a timer (*Call Out automatically every ... min*, 0 = off). If you leave the station with the timer on, the automatic-control rules apply to you.

**Timing:** HF Courier's own announcements (roll call, Call Out) start on JS8's 15-second periods by the PC clock, so they line up with JS8 traffic (Settings: *Start announcements on JS8 periods*). **Decoding never depends on the clock**: HF Courier finds narrow signals anywhere in time, and listens for them all the time.

**HF Courier commands over JS8** (published here so they're open, not codes to hide meaning; they're all buttons, nothing to type):

| Command | Button | Meaning |
|---|---|---|
| `HFC?` | HFC? Roll Call | HF Courier stations: who are you hearing? |
| `HFC CALL SNR HHMM ...` | (automatic answer) | The last 3 HF Courier stations I heard (SNR in dB, time UTC) |
| `HC20 CALL SNR HHMM ...` | Call Out | I'm here; these are the HF Courier stations I hear |
| `HC30 CALL` | Find | Who can reach CALL? |
| `HC31 CALL [HOP SNR ...]` | (automatic answer) | I can reach CALL, through these hops at these SNRs (no hops = it's me) |
| `HC40 FREQ` | QSY TO ? | Please QSY to FREQ MHz |
| `HC41` | (Yes) | OK, going there |

**QSY TO ?** On the other station a small pop-up asks *"W7ABC asks you to QSY to 7.1125 MHz. Yes / No"*. It closes by itself after 10 seconds and then does nothing. **Yes** sends the OK (HC41) first, on the current frequency, and HF Courier tunes the radio through flrig only after JS8Call has sent it. If JS8Call doesn't confirm within 30 seconds, HF Courier asks before tuning. **HF Courier never changes the radio's frequency without the operator's own action** (the Freq dropdown, or Yes here).

Keyboard-to-keyboard chat stays in JS8Call and your other programs.

## Frequencies and bands
Keep your HF Courier frequencies in the **frequency table** (**Edit** next to the **Freq** dropdown, or Settings > **Frequencies...**): each row is a frequency and a description, with Add, Change, Delete, Move up/down and Save. Write a frequency as `7.1125`, `7112.5` (kHz) or `7.112.5`. Pick one from the **Freq** dropdown on the main window (it shows `7.1125  40m home`): HF Courier tunes the radio through flrig and says so in the log. It also follows the radio when you change frequency there.

**Stations heard is kept per band.** A station heard on 40 m doesn't count on 20 m: propagation differs by band and time of day, and distance alone says little (20 m works long-haul by day and dies at night; 80 m at night and 40 m by day are regional). When you change bands, HF Courier switches to that band's list.

## Roll Call (parallel check-ins, WSJT-X style)
Without JS8Call, **HFC? Roll Call** runs this roll call (anything typed in the message box is sent as the roll-call text). Every listening station with Network ON that isn't connected checks in automatically (Network OFF: it asks **Check in?**), and **up to 7 stations check in at the same time**:

* **The 500 Hz is split into 7 narrow check-in channels,** 62 Hz wide and 70 Hz apart (1290–1710 Hz). Each check-in is a robust 8-FSK signal (11.4 s) carrying the callsign and up to 8 characters of status. Net control decodes every one it finds in the passband at once, like WSJT-X.
* **Roster stations get a fixed position.** The roll call carries net control's roster in order. Position 1–7 is group 1, channels 1–7; position 8–14 is group 2; and so on. Groups follow one after another, 15 s each (one JS8 period). Known stations never double.
* **New stations pick a random free position** from the open positions (7 by default, set in Settings). Net control adds them to its roster, so next time they have a fixed position.
* **No clock sync is needed to take part.** Each station counts its slot from the end of the roll-call frame itself. Net control starts the roll call on a JS8 period and sends the gap to group 1 in the frame, so the groups line up with JS8 periods, but nobody's clock has to be right.
* **Automatic frequency correction:** each station measures how far off frequency net control sounds and corrects its own check-in to match, so the radios' dials can be off by ±40 Hz and check-ins still land on the right channel.
* **Confirmation:** at the end, net control sends the list of stations it logged. Each station sees either "logged your check-in" or "did NOT log your check-in".
* **Second chance.** If a roster station is missing or new stations checked in (two new stations can pick the same channel and step on each other), the list also opens one more group: every station that wasn't logged checks in again on a new random channel, and so does a station that missed the roll call itself but hears the list. One extra round; a crowd of newcomers gets 2 groups (14 channels) to spread out in.
* **Enough open positions:** net control opens at least 1.5 positions for every HF Courier station it has heard lately that isn't on its roster.
* Every station on frequency also decodes the check-ins and sees who checked in. No one starts other transmissions until the roll call is over.
* **HFC? answers.** By default the roll call is an HFC? (Settings: *My roll calls ask HFC?*): after the check-ins, each station sends a second short signal in its own slot with the last 3 HF Courier stations it heard, their SNRs and how long ago. All 7 stations of a group still send at once. **Every station on frequency** learns these links. This roughly doubles the roll-call time, so turn it off if you only want attendance.
* **A weak check-in next to a strong one is still found:** after decoding, HF Courier subtracts the signals it found and decodes again.

How long it takes, and how weak a signal works (from simulation):

| Net size | Time |
|---|---|
| up to 7 stations (+7 open) | ~45 s (~75 s with HFC? answers) |
| 13 stations | ~65 s (~127 s with HFC? answers) |
| 20 stations | ~80 s (~140 s with HFC? answers) |

* Check-ins decode down to about **−15 dB SNR** (all 7 at once).
* The roll-call frame and the confirmation list are reliable down to about −6 dB, so net control should be the best-equipped station.
* The status text uses letters, numbers, space and `/ . -` only, up to 8 characters (e.g. `PWR OK`, `QRV`, `NEED HLP`).
* The roster on the right shows each station's position. **Move up / Move down** changes the order, and **Forget selected** removes a station.

## Group roster (CSV import)
* In the right panel, click **Import CSV** and choose your group's roster file. The file needs a `Callsign` column; Region, Name, Role, Tier, State and GRID6 are used when present. Duplicates and blank rows are skipped.
* **Roll call list** picks who gets fixed check-in positions: *Heard stations* (learned on the air), *Whole group*, or one region (from the file's Region column). Your own region is selected after import.
* In each region, Hub and Alt-Hub stations come first, then the rest in file order. One roll call holds up to 49 stations.
* Names and regions show up next to callsigns in check-ins and messages.

## Sending messages and files (no manual connect)
* **New Message / Attach** opens a message window with To, Subject, the message text and **Attach files...** (up to your file size limit, 5 KB by default - see Limits). Under the message it shows an estimate: time on the air, time to reach the station (with hops, sessions and cooldowns). A send estimated over 8 minutes asks first (Settings > Limits). Press **Send** and you're done. HF Courier queues it, connects to the station by itself (directly, or through relays if it can't hear it), delivers the message with its attachments, and disconnects.
* The quick box at the bottom works the same way: type a callsign in the Call box, type a line, and press **Send**. If you're already connected to someone, Send is normal live chat.
* The receiving station sees the message with sender, relay path and subject. Attachments are saved automatically. **Received files** opens that folder.
* The chat shows "Delivered: ..." when the station has it, or "Handed to relay X: ..." when a relay is carrying it onward.

## New in 1.9.9
**Network OFF means nothing goes out by itself.** With Network OFF, HF Courier only transmits when you press something. Where it used to act on its own, it now asks with a small pop-up that doesn't stop anything else:
* a roll call: **Check in?** (the question closes when your check-in moment has passed). No HFC? heard-list answers in this mode.
* a station asks for traffic you hold, or you hear its Call Out: **Send now?**
* a station offers to carry traffic you hold (missing link): **Send now?**
* someone holds traffic for you: **Get your traffic?**
* a file transfer was cut off: **Resume?**
HF Courier stays quiet for searches for other stations, Get file requests and HFC?. It still answers a station that calls **you** by name (a connect, or a Find for your call), so people can reach you.
The optional automatic Call Out timer becomes a reminder pop-up.

**Limits** (Settings > Limits, and the same five dropdowns in the New Message window). They keep long data runs from overheating a radio's final amplifier:

| Limit | Default | Choices |
|---|---|---|
| Minimum SNR to start a file (both ways) | −3 dB | −8 to +3 dB |
| Minimum SNR to keep a file going | −5 dB | −10 to 0 dB |
| Max time per file (per connection) | 7 min | 3 to 15 min |
| Max file size (sending, relaying, receiving, Get file) | 5 KB | 2 to 50 KB |
| Cooldown between file transfers | 5 min | Off, 2, 5, 10, 15, 30 min |
| Ask before sends longer than | 8 min | Off, 5, 8, 15, 30 min |
| TX duty limit (time on the air in any 10 minutes) | 50 % | Off, 30, 50, 75 % |

* Short texts, ACKs, Call Outs, check-ins and EMERGENCY are never held back. Only file sending waits.
* **Starting a file (2.0.6):** each hop must be heard at the start minimum **both ways** (how you hear it, and how it says it hears you). If one direction is too weak, the file waits in the Outbox with the reason; texts still go.
* **Keeping it going:** if the signal drops below the keep-going minimum during a file, it pauses and resumes later from where it stopped.
* **A station that doesn't answer (2.0.6):** HF Courier makes one round of 4 calls, then waits 5, 10, then 20 minutes, at most 3 rounds an hour. It calls again sooner, after a random 15-60 s, when that station is heard on HF Courier again. If you hear the station but it doesn't answer you, the log says it may be a one-way path, and no files go to it until it answers. Retry and Connect always go out straight away.
* One file per connection; the cooldown starts from the last file data the other station confirmed (Get file blocks count too). An unanswered try doesn't start it.
* While file traffic waits, the **Forward** button counts down (e.g. *Forward 2 waiting 3:12*) and the Outbox says "cooling down, sends at 14:05". Click the Forward button for **Send now anyway? Yes / No**.
* A file bigger than the receiving station's limit is refused: the receiver says so in its disconnect, and the sender holds it with the reason (no retries).
* Relays use their own limits.

**HAVE? before any file goes out.** When HF Courier connects to deliver a file through the network, it first asks `? 7KQ9 3MXP` (queue IDs). The other station answers each one: **HV** (already has it), **DL** (already delivered to its destination) or **NE** (needs it), or tells which part it already holds. Only what's needed is sent, and a pop-up shows what was skipped and about how much airtime that saved (it closes by itself after 30 s). Short text messages skip the question (asking would take longer than sending).

**Resume.** When a file is cut off (the max time per file, or a link that drops), the receiving station keeps what arrived for 48 hours. After the cooldown a pop-up asks **Resume sending R4T2 to W7XYZ? 60% already sent.** With Network ON it continues by itself after 15 s if you don't answer; with Network OFF it waits for your Yes. Only the missing part is sent. **Retry** in the Outbox resumes too.

**Held traffic goes when its station is heard.** When you hear the Call Out of a station you hold traffic for, HF Courier starts delivering within 4 seconds (Network OFF: it asks first).

**Calls stay on 1200 Hz.** A call goes out on the main channel, where every station listens (including Slow PC stations, which hear only that one). It moves to 600 Hz only if another HF Courier link is actually running on 1200 Hz; noise or other modes don't move it.

**Find searches once.** One search, 45 s for answers; if none, the message is held and your next Call Out tells the net you hold it.

**Roll calls run on JS8 periods again**, so the check-in groups line up. Everything else still keys up right away (4 s at most).

**Also:** waterfall smoothing (Settings > Station: Off / Low / Medium / High, default Medium); the new globe icon on the window, the taskbar and a desktop shortcut (Windows: made once on first start, and by the installer); and **Report a problem** (top bar).

### Report a problem
Click **Report a problem**, write a few lines about what happened, and click **Save report...**. You choose where the zip goes on your computer. Send it to **K7VDA on Telegram**. The zip holds your description, HF Courier's log for today and yesterday, your version and settings, and the stations heard (callsigns, SNR, times). It leaves out your roster, message contents, passwords and keys.

## Quick to key up (1.9.8)
* HF Courier listens all the time, so when you press a button it already knows whether the channel has been quiet. Quiet: it keys up right away (about 0.1 s in tests for Call Out, Roll Call, messages, Find, Get file and Connect). Busy: it waits for the other station to finish, then at most 4 s.
* No more waiting for JS8 periods (was up to 15 s). Find answers, Get file offers and missing-link offers now come within 4 s, best first; stations that hear a better answer start stay quiet.
* Listen-before-talk ignores the faint false "maybe a signal" readings noise produces (it used to hold off about 12% of the time on a quiet band); inside a link every possible frame still counts.

## Themes (1.9.13)
* **Settings > Station > Theme** picks the colors: Olive drab (default), Desert, Maritime, Brass, Hunter green, Mahogany, Rose, Lavender dusk, Teal garden, or Night (red). All are dark and low-glare. The new colors show at once, with no restart. The main window now has the same look as UVLink (CustomTkinter 5.2.2, in `ui_kit.py` and `themes.py`): UVLink's rounded look: buttons, entry boxes, dropdowns and panels. The layout and every button's place are the same as before, all on one screen. Settings and the other windows keep the older, simpler look. If CustomTkinter isn't installed, HF Courier still starts with the older look: run the installer again, or `pip install customtkinter==5.2.2`.

## Transmitting is always your call (1.9.12)
* HF Courier never stops you from transmitting when you decide to. It listens first and waits for a clear channel; if the channel stays busy for 60 seconds, **Transmit anyway** lets you go ahead. It does not try to recognize other programs' signals, and nothing switches your transmitter off.

## Transmitting through JS8Call: frequency check (1.9.12)
* JS8Call transmits wherever your radio's dial is. Before HF Courier sends anything through JS8Call (a roll call, a relay, a command), it runs the same frequency check it uses for its own signals, over the whole 300-2700 Hz span of the JS8 passband.
* **Outside your band privileges (2.0.8):** a friendly reminder says *This frequency is outside your band privileges. Your signal would be at X-Y MHz.* with **Send anyway / Cancel**. **Send anyway** sends it at once (a JS8 command held in the last 2 minutes goes too), and the reminder stays quiet until you change frequency. **Cancel** sends nothing; press the button again and it asks again. Your country and license class in Settings are used only for this reminder.
* If the radio's mode is wrong or HF Courier can't read the dial, the reminder says that instead, with the same buttons and **Open Settings**.

## Channels (1.9.7)
* **Every channel listens before it transmits**, so HF Courier never keys up on top of anyone, on any channel.
* **Idle, HF Courier receives on every channel it uses.** A transfer can start on any free channel: when channel 2 is busy with someone else's transfer, the next one goes on channel 1 (or 3–4 when both stations have them on), so two transfers can run at the same time. In the simulator two 2.5 KB transfers finished together in the time one takes alone (420 s against 2 × 213 s).
* **Older radios:** HF Courier compares the band noise on each channel with the main channel. A channel whose outer edge is 10 dB lower than the main channel's is outside the radio's receive filter, so it's left out (and logged) until a wider filter brings it back. In the simulator a 2.1 kHz filter dropped channel 4 and kept 1–3; a normal radio kept all four.
* **Slower computers:** Settings > Channels > *Slower computer* listens on the main channel only.
* **Turn order in a crowd:** with 4 or more stations heard in the last 2 minutes, stations take turns after the channel clears instead of a random wait: EMERGENCY first, then the group roster order, guests last, and the order rotates every 15 s so nobody is always last. Every station works the order out from what it already knows, so nothing extra goes on the air; 1.5 s per place in line.
* **Retries:** Settings > Speed & Links > *Retries* (default 3, up to 5).
* **Resource use:** the status bar shows HF Courier's real CPU and memory use, measured by the computer (needs the `psutil` package, installed by the installer). Four channels cost about 4 MB of memory and under 10% of one CPU core in tests.

## FLMSG forms
* **Over HF Courier:** attach the form file FLMSG saved (ICS-213, radiogram, your group's custom forms) to a New Message. HF Courier carries it with full error correction, relays it and holds it for pickup like any other message. It arrives exact (simulator: 2 minutes at −3 dB, direct or through a relay).
* **Forms** (bottom bar) lists the FLMSG forms in Received files, with **Open in FLMSG**. Settings > FLMSG > *Also copy received forms to FLMSG's folder* puts a wrapped copy in NBEMS.files/WRAP/recv as well.
* **From fldigi:** turned off in 1.9.12. Reading fldigi's XML-RPC port could freeze fldigi, so HF Courier no longer contacts fldigi at all. It will come back once there is a safe way to do it.

## Partial files: every station keeps the blocks it hears (1.9.7)
* Any HF Courier station that hears a Get file transfer keeps every good block, even when the file isn't for it, and saves the whole file when it has all of them (receive only, it never keys up for this).
* A file fill that stops short keeps its blocks. **Partial files** (bottom bar) shows each one with a block map and **Get missing blocks**, which asks the net only for the blocks still missing.
* Your own file fills: with **Network ON** HF Courier asks for the rest by itself once, 10 minutes after the transfer stopped; with Network OFF it tells you and waits for you.
* Partial files are kept 48 hours (Settings > Network) and survive a restart.

## Radio column (2.0.1)
Beside the waterfall (the window is wider by that much, so the waterfall keeps its size):
* **TX/RX:** RX, TX (with who you're sending to), TX · JS8Call, TX · other program (when flrig reports it), TX · Tune / Auto ALC, and WAIT while the Arbiter hasn't said go.
* **Frequency** read from flrig. Click the top half of a digit to go up, the bottom half to go down, or scroll over it; click a digit and use the arrow keys. The radio only changes when you do this.
* **Mode** (amber if it isn't a data mode), band and the description from your frequency table.
* **Power** setting: scroll for 1 W steps, click the top or bottom half for 5 W, double-click to type it. Through flrig, if your radio lets flrig set power.
* **Meters:** S-meter on receive; power out, SWR and ALC while transmitting (SWR amber above 2:1, red above 3:1; ALC amber above 0). Off in Low power.

**Tune** sits next to **TX drive**. **Auto ALC adjust** sits in the radio column under the power (2.0.2).
* **Auto ALC adjust** sends a steady tone with HF Courier's TX drive starting at 0 and raises it step by step while it reads the radio's ALC through flrig. At the first sign of ALC it backs off to ALC 0 and keeps that drive (saved per band). Only HF Courier's own TX drive changes, never anything in the radio or in Windows. It reads the ALC through flrig, or on newer Yaesu radios (FT-991A, FT-891, FTDX, FT-710) straight from the radio's meter. HF Courier tries one reading before anything keys up; if flrig doesn't answer within 1.5 s, it says so, sends nothing, and doesn't ask flrig again until you restart HF Courier. Then set TX drive by hand with Tune.
* **Your antenna tuner:** use your radio's own tuner buttons. HF Courier doesn't control the tuner, because every radio does it differently (and with a resonant antenna you may not want it at all) (2.0.2).

## Safer sending (2.0.1)
* **Are you there?** When a data frame gets no answer on a decent link (0 dB or better), HF Courier first sends a short question instead of the whole frame again. If only the answer was lost, nothing is resent. On a weak link the frame itself is the likely loss, so it's resent right away.
* **Busy:** a station calling you while you're in a link (one that can't hear your link) is told you're busy. It stops calling and tries again a few minutes later.
* **Do you already have it?** is asked before every file. For a file you send to the station you're connected to, the question (a tiny code frame) goes out together with the start of the file, so there's no extra wait; if the other station already has it, it says so and the rest isn't sent (2.0.2).
* **Stand by:** when more files for a station wait behind your cooldown, that station shows "Stand by for m:ss" until they come.
* **OFDM peaks** (HF4-HF8) are now kept at the Tune tone's level and filtered, so a drive set with Tune or Auto ALC adjust keeps them out of the ALC and clean. Thanks to WM8Q for pointing out the OFDM peaks.

## Shared files (2.0.1)
* **Settings > Shared files:** Browse for your **HF Courier folder** (your own files; blank = HFCourier/files), your **FLAMP folder** (where FLAMP saves what it receives) and your **FLMSG messages folder**. HF Courier never looks for these by itself.
* **Shared files** (bottom row) lists the files in those folders. **Nothing is shared until you add it:** Share selected, Stop sharing selected, Browse... for any other file. The first time a folder already has files, HF Courier asks once whether to share them all. Files over your file size limit show as "too big to send". **View HF Courier / View FLAMP / View FLMSG** open the folders. Only the file names are saved in your settings.
* Each file shows a short **ID** made from its contents, so the same file has the same ID at every station.
* Shared files are offered when someone uses **Get file** (as Received files are, if Settings > Network says so).
* **New Message / Attach** has a folder and file dropdown for those folders, plus **Browse...** for any other file.
* **Get file** asks first if you already have the file ("Get it again?") or part of it ("Get only the missing blocks?").

## Taking turns with the Arbiter (2.0.1, optional)
For stations that run several programs on one radio, WM8Q's **Arbiter** lets them take turns instead of keying on top of each other. Settings > Arbiter > *Coordinate with the Arbiter* (off by default; port 7390). While the Arbiter is running, HF Courier asks before each key-up of its own signal and keys when the Arbiter says go, usually within a fraction of a second. If something you pressed is held, the radio column shows **WAIT** and a **Send now** button that transmits right away. During a link HF Courier never waits more than 2 s, and in EMERGENCY 1.5 s. If the Arbiter stops answering, HF Courier transmits as usual within about 3 s. What HF Courier sends through JS8Call is JS8Call's to ask for: the Arbiter only holds JS8Call if it's the Subspace build of JS8Call. Details in PROTOCOL.md §8f. Thanks to WM8Q.

## Get file: up to four stations send one file at once
**Get file...** (bottom bar) asks the net for a file by name, for example a bulletin or form other stations already received. Any station with **Network ON** that has a file with that name in its **Received files** (within its file size limit, and not cooling down), and has *Send my Received files when someone asks* on (Settings > Speed & Links, on by default), offers it.

* **Stations offer one at a time, called by your HF Courier (1.9.11).** Your request names the stations you hear best right now, best first; each one answers in its turn, and a station that doesn't have the file just stays quiet for 2 s. Stations you didn't name get their own turns after that, spread by callsign so they don't talk over each other. No roster is needed, and an old or missing roster doesn't matter. It stops calling as soon as it has one station per channel.
* HF Courier picks the version most stations have (same size and checksum) and the best-heard stations that offer it: one per channel you have on (2 with channels 1–2, 4 with channels 3–4 too).
* **They send at the same time,** each on its own channel. Your HF Courier listens on all of them and tells each station which blocks to send next (simulator, 2,000 bytes at +6 dB: 187 s from one station, 99 s from two, 74 s from three, 69 s from four).
* If one of them fades out, the other carries on alone. With only one station offering, it all goes on the normal channel.
* The file is checked (SHA-1) before it's saved in your Received files.
* Your radio's receive filter should pass 300–2700 Hz (a normal 2.4 kHz SSB width is fine; the passband check leaves out any channel your filter cuts off).

## Network: Find a station and relay through other stations
**Network ON/OFF** (top right) decides whether other stations may use yours as a relay. When it's ON, your station answers searches with paths it knows and accepts messages and files for other stations, then delivers them onward. When it's OFF, your station only answers searches for its own call.

**Find:** type a callsign in the Call box and press **Find**. Only stations with a measured path transmit:
1. HF Courier first suggests a path from **recent SNRs** it already knows on this band: everything it heard, HFC? answers, Call Outs, links and other stations' search answers.
2. It sends one search (through JS8Call as `HC30 CALL` when JS8Call is running).
3. **The target answers first**, within a couple of seconds, and repeats its answer once about 12 s later in case the first one was lost.
4. **Stations with Network ON answer only if they have a measured path** to the target on this band (every hop −8 dB or better, from their own Stations heard; a hop heard in one direction only counts 3 dB weaker). They answer strongest-path first, after the target's quiet window. A station that hears an equal or better answer stays quiet. **Stations without a path don't transmit at all**: nothing is passed on blindly, so the band doesn't flood.
5. HF Courier waits 4.5 s after the last answer, then picks the path with the shortest estimated delivery time for your message (every hop's speed plus link setup), using its own Stations heard for the first hop. It searches only once. If nothing answers and its own Stations heard and HFC? answers still show a path that should carry data (every hop −9 dB or better), it tries that path. Only if there's none does it tell you nobody reported a path: run an **HFC?** roll call or ask that station to **Call Out**.

**Stations you hear well are sent to directly.** If Stations heard shows the station at +3 dB or better (heard within 2 hours), HF Courier connects straight to it with no search. If it doesn't answer, HF Courier avoids that hop for 30 minutes and searches the network for another path.

**Weak links are double-checked.** A station that checked in at −6 dB counts as "heard", but a 3 KB file over that link would take a quarter of an hour. If the best path HF Courier knows has any hop weaker than +3 dB, it still searches the network first. It then uses whichever is faster: a path from the answers or the one it already knew. If nothing better turns up, it uses the known path.

**Delivery:** for any message, HF Courier uses the best known path, or searches first. It then connects to the first relay automatically, sends the message, and disconnects. Each relay stores the message and forwards it the same way (store-and-forward, with ARQ on every hop). The receiving station sees who it came from and which relays it went through. If a hop doesn't answer, the relay tries again later (3 tries).

## Settings
* **Logs:** everything in the chat and log panes is also saved to `HF Courier/logs/YYYY-MM-DD.txt`.
* **Audio devices:** the list shows only devices that are plugged in and working, with the system default first. If you plug in a radio or USB sound card while Settings is open, press **Refresh audio devices**. Devices are saved by name, so it still finds your radio's codec if Windows renumbers devices.
* **Audio input / output:** the radio's USB audio codec. 48000 Hz works on almost every sound card.
* **Settings are in tabs:** Station, Radio & Audio, Frequencies, JS8Call, Roll call & Call Out, Station ID, Speed & Links, LAN test. Saving Settings keeps Stations heard, links and the Outbox.
* **TX drive (main window):** the **TX drive** slider under the status bar changes the audio level live, even in the middle of a transmission, and is remembered **per band**. **Tune** sends a steady 1500 Hz tone straight away, with no Yes/No (30 s at most, click again to stop; only where you may transmit): set the radio's power to what you want (e.g. 35 W), then raise the drive until the power just gets there with **little or no ALC**. During fast transfers (HF4–HF8) the power meter reads lower than on Tune because of the signal's peaks; that's normal, don't turn it up. 16QAM/64QAM need a clean, linear transmitter (no ALC action, no speech processor).
* **Max speed level:** lower it (e.g. to 5) if the band is poor or your radio's ALC/linearity can't handle 64QAM cleanly.
* **Response timeout:** default 5 s. Raise it if you use a long TX delay or a slow PTT.
* Settings are saved in `~/.hfcourier.json`. Received files go to `~/HFCourier/received`.

## Operating
* Every HF Courier station you decode (connections, roll calls, HFC? answers, Call Outs, searches, broadcasts, even traffic between other stations) is listed under "Stations heard" for the band you're on. Double-click a call to put it in the Call box.
* **Connect** (one button: it turns into a red **Disconnect** while linked) is only needed for live keyboard chat. Messages and files don't need it (see above). While any link is up, a green **CONNECTED to <call>** banner shows the channel, SNR, speed level, time connected and progress, and the window title says CONNECTED too. **Broadcast** sends a one-way message to the call in the Call box, or to ALL if it's empty; with nothing typed it opens a small To / Message window.
* **Waterfall markers:** a frequency scale, channel labels, callsign tags with SNR (JS8 stations in blue) and a red arrow under the channel HF Courier will transmit on. Settings > Station > Waterfall markers turns them off.
* **Stations heard** marks each reading **(HFC)** (HF Courier's own modem) or **(JS8)** (an HF Courier command heard through JS8Call). HF Courier's own reading wins.
* **JS8 relay window:** *Show* picks JS8Call heard stations (everything JS8Call decodes) or only JS8Call stations using HF Courier, strongest first. A station that only uses HF Courier is offered as an HF Courier message instead.
* The link disconnects after 15 minutes with no traffic (you can change this in Settings).

## Testing without a radio
`python sim_test.py` runs both stations through a simulated noisy HF channel: modem sensitivity, false-alarm rate, then full sessions at +15, +3 and −5 dB.

## Fresh install (new users)
1. Unzip `HF Courier-x.y.z.zip` anywhere (e.g. `C:\HFCourier`).
2. Double-click the installer for your system (**Install (Windows).bat**, **Install (Mac).command**, or **install_linux.sh**).
3. Start HF Courier and enter your callsign in Settings. It copies the sound card and PTT from JS8Call/WSJT-X/fldigi if they're installed, then runs the flrig check.
4. No radio? Use **LAN test** mode, or the **Virtual Net** simulator, to try everything on a home network.

## For developers / researchers
* **hfcourier.py** is the whole program in one file: modem, ARQ protocol, network/relay, roll call, GUI and audio drivers. The protocol is documented in the comments at the top of each section. Main parts:
  * Modem: 14-tone preamble whose pattern names the frame format, then one convolutionally coded block (soft Viterbi, interleaved over the whole block). HF1–HF3 are MFSK; HF4–HF8 are 16-carrier pilot-aided OFDM (QPSK/16QAM/64QAM).
  * `Receiver`: streaming sync (several candidates at once), block decode, soft combining of repeats.
  * `Engine`: the protocol state machine. Time is passed in, so it runs the same live and in simulation.
  * `nb_*`: the narrow parallel roll-call check-in modem.
  * `AudioDriver` / `NetAudioDriver`: sound card and LAN audio.
* **test_far_station.py SEED** runs a random 24-station map faster than real time: an HFC? roll call, then a 3 KB message to the farthest station.
* **hfcourier_virtual_net.py** is the band simulator. It imports `hfcourier` and runs `Engine`s for the virtual operators.
* **sim_test.py** has offline tests, faster than real time: `python sim_test.py modem | arq | speed | rollcall | relay`.
* Dependencies: numpy, scipy, sounddevice, reedsolo, pyserial (see requirements.txt). Python 3.9 or newer.
* Map outlines in the simulator: Natural Earth (public domain).

## On-air test log

Turn on **Settings > Station > On-air test log** when you test on the air. A red **TEST LOG** tag shows in the status bar while it's on. HF Courier writes one line per event to `logs/testlog-YYYY-MM-DD.txt` (UTC times, tab-separated, so two stations' logs line up):

* **RX:** every frame heard: type, speed level, SNR, frequency offset, decoded or FAILED, and which station.
* **TX:** every frame sent: type, level, size.
* **LINK-UP / LINK-DOWN:** each link, with a summary: seconds, frames, failed decodes, "are you there?" checks, levels used, average and lowest SNR, and why it ended.
* **FILE-IN / DELIVERED:** files received (size, hops) and messages delivered, with the link time.

It never records message or file contents or names, and nothing is written during EMERGENCY. **Report a problem** puts today's and yesterday's test logs in the zip. Turn it off when you're done testing.

## Credits
* **WM8Q**: the Arbiter (taking turns with other programs on one radio) and the advice on OFDM peaks.

## License
Copyright (C) 2026 MRVDA and contributors. HF Courier is free software under the **GNU General Public License v3.0** (see `LICENSE`). You may use, copy, share and change it. If you share a changed version, you must keep this copyright notice, publish your source code, and release it under the same license. HF Courier comes with no warranty.
