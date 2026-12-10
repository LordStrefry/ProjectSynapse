# Using SYNAPSE from your other devices (Tailscale)

SYNAPSE runs on one computer: the **host**. Every other device (an iPhone, the Microsoft tablet, the Zephyrus or
the Galaxy Book) opens it in a browser over [Tailscale](https://tailscale.com), a private network that is free for
personal use.

- SYNAPSE keeps listening on `127.0.0.1` only. Tailscale Serve forwards requests from your tailnet to it.
- Only devices signed in to **your** Tailscale account can reach the address. Nothing is put on the public internet.
- Each device also has to be **paired** with a one-time code. A device on your tailnet that is not paired gets
  nothing.

> **Testing status.** This setup was tested with recorded and simulated Tailscale output, and with a browser that
> pretended to come through Tailscale Serve. It has **not** yet been tried on a real tailnet with your iPhone,
> tablet and laptops. The checklist at the end is the test to run.

## 1. On the host (the computer that runs SYNAPSE)

Use the gaming desktop as the host: it has the most memory and the best GPU for local models.

1. **Install Tailscale** from tailscale.com/download (Windows installer) and sign in.
2. **In the Tailscale admin console** (login.tailscale.com, page **DNS**):
   - turn on **MagicDNS**, which gives each device a private name such as `desktop.tail1234.ts.net`;
   - turn on **HTTPS certificates**. The iPhone needs HTTPS to install SYNAPSE as an app, to keep notes offline and
     to use the microphone.
3. **Start SYNAPSE** (`Start SYNAPSE.cmd`).
4. **Let SYNAPSE check and set up Tailscale.** In a terminal in the SYNAPSE folder:

   ```powershell
   .\synapse.cmd remote           # checks each step and lists what is still to do
   .\synapse.cmd remote --serve   # runs `tailscale serve --bg 8765` for you, after asking
   ```

   `remote --serve` never turns on Funnel. If Windows refuses the change ("access denied"), run that terminal **as
   administrator** once.

   When everything is ready, `synapse remote` prints the address your devices will use, for example
   `https://desktop.tail1234.ts.net`, and the list of devices on your tailnet.

5. **Optional:** `.\synapse.cmd remote --apply` saves that address in SYNAPSE's settings. Pairing links then use
   it even when Tailscale is not running. Without `--apply`, SYNAPSE recognises the address on its own while
   Tailscale runs (setting `server.trust_tailscale_name`, on by default).

The same steps are in the app: **Settings → Devices** shows **Ready**, **Not ready** or **Exposed**, with each
missing step and a **Check again** button.

## 2. On each other device

Do this once per device. You need the host to be on, with SYNAPSE and Tailscale running.

1. **Install Tailscale** on the device and sign in to the **same account** as the host.
2. **Get a pairing code on the host:** **Settings → Devices → Pair a phone, tablet or another computer**, or
   `.\synapse.cmd pair`. The code works once and expires after 10 minutes.
3. **Open the address on the device** and enter the code.

### iPhone

- Scan the QR code from the host's **Settings → Devices** with the Camera app. It opens in Safari.
- Before entering the code, tap **Share → Add to Home Screen**, then open SYNAPSE from the home screen icon and
  pair there. On iOS, an app added to the home screen keeps its own storage, separate from Safari's.
- Keep Tailscale connected (its VPN switch on) whenever you use SYNAPSE away from home.

### Microsoft tablet (display and control)

- Open the address in **Edge**, then use the install button in the address bar (or **… → Apps → Install this
  site as an app**). It then opens in its own window. Edge can also start it when you sign in to Windows
  (`edge://apps`).
- The tablet only displays SYNAPSE and sends requests to the host. It does no AI work itself.

### Zephyrus and Galaxy Book (laptops)

- Open the address in Edge or Chrome and install it the same way as on the tablet.
- Today a laptop is a remote screen for the host. Using a laptop's own processor or GPU for SYNAPSE work (NEXUS
  workers) is planned for V0.4 and is not built yet.

## 3. Day to day

- **The host must be on.** When it is off or asleep, the phone shows that SYNAPSE is offline. Notes you opened
  recently stay readable, and new questions and notes wait in a queue until the host is back.
- **Signing out a device:** **Settings → Devices**, or `.\synapse.cmd devices`. A sign-in lasts 90 days.
- **A new device later:** steps 2 and 3 again. Nothing changes on the host.

## Troubleshooting

| What you see | What it means | What to do |
|---|---|---|
| "SYNAPSE does not recognise this Tailscale address yet" | SYNAPSE has not seen this name from Tailscale yet. It checks every 2 minutes, and straight away when this happens. | Wait a few seconds and reload. If it persists, run `.\synapse.cmd remote` on the host. |
| "This host name is not configured for SYNAPSE" | The address is not this computer's Tailscale name. | Use the address `synapse remote` prints, or add the name to `server.allowed_hosts` if you meant it. |
| The address does not load at all | Tailscale is off on the device or the host, the host is asleep, or Serve is not set up. | Check that both show **Connected** in Tailscale; run `.\synapse.cmd remote` on the host. |
| "Tailscale refused the change for this user" | Changing Serve needs more rights. | Windows: run the terminal as administrator once. Linux: `sudo tailscale set --operator=$USER`. |
| "This version of Tailscale is too old" | `tailscale serve --bg` needs a recent version. | Update Tailscale on the host. |
| Settings show **Exposed** | Tailscale **Funnel** is publishing SYNAPSE on the internet. | Turn it off: `tailscale funnel reset`. Sign-in still protects SYNAPSE, but it should not be public. |
| "This page is open over plain HTTP from another device" | The device opened SYNAPSE without HTTPS. | Use the `https://…ts.net` address. Install, offline notes and the microphone need it. |
| It works at home but not elsewhere | Tailscale ACLs, or another VPN on the device. | Make sure your tailnet's access rules let the device reach the host, and turn off other VPNs. |

## What SYNAPSE does and does not do with Tailscale

- It runs only two read-only commands on its own: `tailscale status --json` and `tailscale serve status --json`.
- It changes Tailscale only when you run `synapse remote --serve`, and then only with `tailscale serve --bg <port>`.
- It never runs `tailscale funnel` and warns if Funnel is on.
- It does not read or store your Tailscale account name or email. It shows device names and online status only.

## Physical test checklist

Tick these on the real devices. Until then, this feature counts as tested by simulation only.

- [ ] Host: `synapse remote` shows Tailscale connected, MagicDNS name, HTTPS enabled.
- [ ] Host: `synapse remote --serve` sets up Serve; `synapse remote` then prints the `https://…ts.net` address.
- [ ] Host: **Settings → Devices** shows **Ready** and lists the other devices with the right online status.
- [ ] iPhone on mobile data (Wi-Fi off): the address opens, pairing works, the app installs from Safari.
- [ ] iPhone: ask a question, open a note, then turn the host off and check the offline banner and queued question.
- [ ] Tablet: installs from Edge, opens full screen, survives a host restart and reconnects.
- [ ] Zephyrus and Galaxy Book: pair, ask a question, upload a document.
- [ ] A device on the tailnet that was never paired gets the pairing screen and no data.
- [ ] With Funnel turned on as a test, Settings show **Exposed**; `tailscale funnel reset` clears it.
