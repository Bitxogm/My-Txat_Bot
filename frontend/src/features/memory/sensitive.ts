/**
 * Warnings shown while writing a memory (spec persistent-memory). None of them blocks saving:
 * the app can't tell a lab IP from a client's, so Void decides.
 */

/** network: IP or domain (soft); secret: password, key or token (prominent); opaque: looks like
 * a flag, a hash or an encoded secret. */
export type SensitiveKind = 'network' | 'secret' | 'opaque';

/** One warning for the memory form. */
export interface SensitiveWarning {
  kind: SensitiveKind;
  message: string;
}

/** The texts Void approved for each warning (spec persistent-memory, "Decisiones"). */
export const WARNING_MESSAGES: Record<SensitiveKind, string> = {
  network:
    'Lleva una IP o un dominio. Si es de un laboratorio o CTF, adelante; si es de un cliente o un tercero, no la guardes.',
  secret:
    'Parece una contraseña, una clave o un token. No guardes secretos en la memoria: van al modelo en cada mensaje.',
  opaque: 'Parece una flag, un hash o un secreto. Revisa que quieras guardarlo.',
};

const IPV4 = /\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b/;
// Candidate IPv6 (with :: compression); hasIpv6 checks it is not just a time like 10:30.
const IPV6 = /(?:^|[^\w:])([0-9a-f]{0,4}(?::[0-9a-f]{0,4}){2,7})(?![\w:])/gi;
const DOMAIN = /\b(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+([a-z]{2,24})\b/gi;
// Dotted names that are files or tools, not hosts.
const NOT_TLDS = new Set([
  'txt',
  'md',
  'py',
  'js',
  'ts',
  'tsx',
  'sh',
  'json',
  'yaml',
  'yml',
  'conf',
  'cfg',
  'ini',
  'log',
  'html',
  'php',
  'exe',
  'zip',
  'gz',
  'tar',
  'deb',
  'rpm',
  'iso',
  'ova',
  'pcap',
  'xml',
  'csv',
  'db',
  'sql',
  'pdf',
  'png',
  'jpg',
  'kdbx',
  'ps1',
  'bat',
  'rb',
  'go',
  'rs',
  'c',
  'cpp',
  'java',
  'jar',
  'toml',
  'pem',
  'key',
  'crt',
  'cer',
  'env',
  'lock',
  'bak',
  'old',
  'ej',
  'ex',
  'eg',
  'ie',
  'etc',
  'get',
  'set',
  'post',
  'put',
  'join',
  'path',
  'map',
  'run',
  'exec',
  'open',
  'read',
  'write',
]);

const SECRETS = [
  /\b(?:password|passwd|pass|pwd|contraseña|token|secret|api[_-]?key)\s*[:=]\s*\S+/i,
  /\bsk-[A-Za-z0-9_-]{16,}/,
  /\bgsk_[A-Za-z0-9]{16,}/,
  /\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}/,
  /\bAKIA[0-9A-Z]{16}\b/,
  /\bxox[abprs]-[A-Za-z0-9-]{10,}/,
  /\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,}/, // JWT
  /-----BEGIN [A-Z ]*PRIVATE KEY-----/,
];

const OPAQUE = [
  /\b[0-9a-f]{32,}\b/i, // MD5/SHA hashes, hex tokens
  /\b[A-Za-z0-9_]{2,12}\{[^}\s]{4,}\}/, // flag{...}, HTB{...}
];
// base64 candidates; looksEncoded rules out file paths and long plain words.
const BASE64 = /[A-Za-z0-9+/]{32,}={0,2}/g;

function looksEncoded(text: string): boolean {
  for (const [candidate] of text.matchAll(BASE64)) {
    if (candidate.includes('/')) continue; // /usr/share/wordlists/... is a path, not base64
    if (/[A-Z]/.test(candidate) && /[a-z]/.test(candidate) && /\d/.test(candidate)) return true;
  }
  return false;
}

function hasIpv6(text: string): boolean {
  for (const match of text.matchAll(IPV6)) {
    const candidate = match[1];
    const colons = candidate.split(':').length - 1;
    if ((candidate.includes('::') || colons >= 3) && /[0-9a-f]{2}/i.test(candidate)) return true;
  }
  return false;
}

function hasDomain(text: string): boolean {
  for (const match of text.matchAll(DOMAIN)) {
    if (!NOT_TLDS.has(match[1].toLowerCase())) return true;
  }
  return false;
}

/** The warnings that apply to a memory text, most serious first, one per kind. */
export function sensitiveWarnings(text: string): SensitiveWarning[] {
  const kinds: SensitiveKind[] = [];
  if (SECRETS.some((pattern) => pattern.test(text))) kinds.push('secret');
  else if (OPAQUE.some((pattern) => pattern.test(text)) || looksEncoded(text)) kinds.push('opaque');
  if (IPV4.test(text) || hasIpv6(text) || hasDomain(text)) kinds.push('network');
  return kinds.map((kind) => ({ kind, message: WARNING_MESSAGES[kind] }));
}
