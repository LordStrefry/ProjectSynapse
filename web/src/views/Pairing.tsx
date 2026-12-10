import { useState } from "react";
import type { Device } from "../App";
import { Icon, Logo } from "../components/Icon";
import { NeuralBackdrop } from "../components/NeuralBackdrop";
import { InsecureContextWarning } from "../components/SecureContext";
import { errorText, post } from "../lib/api";
import { deviceName, isMobileUA } from "../lib/format";

export function Pairing({ message, locked, onPaired }: { message?: string; locked?: number; onPaired: (d: Device) => void }) {
  const [code, setCode] = useState("");
  const [name, setName] = useState(deviceName());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(message ?? "");
  const ios = /iPhone|iPad/.test(navigator.userAgent);
  const standalone = window.matchMedia?.("(display-mode: standalone)").matches || (navigator as any).standalone;

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    const clean = code.replace(/[\s-]/g, "").toUpperCase();
    if (clean.length < 4) return setError("Enter the code shown on your computer.");
    setBusy(true);
    setError("");
    try {
      const r = await post<{ device: Device }>("/api/auth/pair", { code: clean, name: name.trim() || deviceName(), kind: isMobileUA() ? "phone" : "browser" });
      localStorage.setItem("synapse.device", JSON.stringify(r.device));
      onPaired(r.device);
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="pairing">
      <NeuralBackdrop />
      <form className="pair-card" onSubmit={submit}>
        <div className="pair-brand">
          <Logo size={48} />
          <div>
            <h1>SYNAPSE</h1>
            <p>Your personal knowledge operating system</p>
          </div>
        </div>
        <h2>Pair this device</h2>
        <p className="muted">
          SYNAPSE runs on your own computer. To use it here, enter a one-time pairing code. Get one by running{" "}
          <code>synapse pair</code> on the computer, or from <strong>Settings → Devices</strong> on a device that is already paired.
        </p>
        <InsecureContextWarning />
        {locked ? (
          <div className="callout-box warn">
            <Icon name="clock" />
            Too many wrong codes. Pairing is locked for {Math.ceil(locked / 60)} more minute(s).
          </div>
        ) : null}
        <label className="field">
          <span>Pairing code</span>
          <input
            className="code-input"
            value={code}
            onChange={(e) => setCode(e.target.value.toUpperCase())}
            placeholder="XXXX-XXXX"
            autoComplete="one-time-code"
            autoCapitalize="characters"
            spellCheck={false}
            inputMode="text"
            autoFocus
          />
        </label>
        <label className="field">
          <span>Name for this device</span>
          <input value={name} onChange={(e) => setName(e.target.value)} maxLength={60} />
        </label>
        {error && (
          <div className="callout-box error" role="alert">
            <Icon name="alert" />
            {error}
          </div>
        )}
        <button className="btn btn-primary btn-block" disabled={busy}>
          {busy ? "Pairing…" : "Pair"}
        </button>
        {ios && !standalone && (
          <div className="callout-box info">
            <Icon name="phone" />
            <div>
              <strong>To install on your iPhone:</strong> tap <em>Share</em> → <em>Add to Home Screen</em> first, then open SYNAPSE from
              your home screen and enter the code there. The installed app keeps its own sign-in, separate from Safari.
            </div>
          </div>
        )}
      </form>
    </div>
  );
}
