/**
 * The one-time sign-in code in a link such as http://127.0.0.1:8765/#pair=CODE.
 * `synapse start` puts a URL-safe random token there (letters, digits, "-" and "_"); a phone link carries
 * the short code without its dash. Returns null when the address has no code.
 */
export function pairCodeFromHash(hash: string): string | null {
  const m = /[#&]pair=([A-Za-z0-9_-]{4,})/.exec(hash);
  return m ? m[1] : null;
}
