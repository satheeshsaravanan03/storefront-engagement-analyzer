/* A fingerprint of a video file, to recognise the same video when it is uploaded again.
   SHA-256 of the file size plus three 1 MiB segments (start, middle, end): quick even for a 500 MB file, and the
   same file always gives the same value. A re-encoded or edited copy gives another one, so it has no saved marks.
   Returns null when the browser cannot do it (no Web Crypto outside a secure page, or the file cannot be read):
   the caller then simply skips remembering marks. */
const SEGMENT = 1024 * 1024;

export async function videoFingerprint(file: File): Promise<string | null> {
  try {
    if (typeof crypto === 'undefined' || !crypto.subtle) return null;
    const size = file.size;
    const starts = size <= 3 * SEGMENT
      ? [0]                                                    // a small file is read whole
      : [0, Math.floor(size / 2) - SEGMENT / 2, size - SEGMENT];
    const parts: Uint8Array[] = [new TextEncoder().encode(`size:${size};`)];
    for (const s of starts) {
      const end = size <= 3 * SEGMENT ? size : s + SEGMENT;
      parts.push(new Uint8Array(await file.slice(s, end).arrayBuffer()));
    }
    const joined = new Uint8Array(parts.reduce((n, p) => n + p.length, 0));
    let at = 0;
    for (const p of parts) { joined.set(p, at); at += p.length; }
    const digest = await crypto.subtle.digest('SHA-256', joined);
    return Array.from(new Uint8Array(digest)).map(b => b.toString(16).padStart(2, '0')).join('');
  } catch {
    return null;
  }
}
