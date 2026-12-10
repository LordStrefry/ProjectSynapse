import { Icon } from "./Icon";

/**
 * Browsers switch off installing the app, offline use and the microphone on plain-HTTP pages opened from another
 * device. This says so, and what to do, instead of letting those features fail silently.
 */
export function InsecureContextWarning() {
  if (typeof window === "undefined" || window.isSecureContext) return null;
  return (
    <div className="callout-box warn" role="note">
      <Icon name="alert" />
      <div>
        This page is open over plain HTTP from another device, so the browser turns off installing SYNAPSE as an app, offline use and the microphone.
        Open SYNAPSE at its Tailscale HTTPS address instead: on your computer, see <strong>Settings → Devices</strong> or run <code>synapse remote</code>.
      </div>
    </div>
  );
}
