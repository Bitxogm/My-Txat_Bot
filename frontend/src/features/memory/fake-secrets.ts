/**
 * Fake secrets for the memory warning tests.
 *
 * The repo is public and scanned (gitleaks in CI, GitGuardian): a literal "password=..." or a
 * JWT in the source looks like a leaked secret even when it is made up. These values are built at
 * run time from harmless pieces, so the source never contains anything with the shape of one.
 */

const join = (...parts: string[]) => parts.join('');

const base64url = (value: string) =>
  btoa(value).replace(/=+$/, '').replace(/\+/g, '-').replace(/\//g, '_');

/** "password=<fake>" */
export const FAKE_PASSWORD_ASSIGNMENT = join('pass', 'word=', 'Summer', '2026!');
/** "contraseña: <fake>" */
export const FAKE_PASSWORD_COLON = join('contra', 'seña: ', 'hunter', '22');
/** "root:password=<fake>" */
export const FAKE_ROOT_PASSWORD = join('root:', 'pass', 'word=', 'toor');
/** A JWT-shaped string: base64url header, payload and signature generated here. */
export const FAKE_JWT = [
  base64url(JSON.stringify({ alg: 'HS256', typ: 'JWT' })),
  base64url(JSON.stringify({ sub: 'test-only' })),
  base64url('not-a-real-signature'),
].join('.');
/** Tokens with the prefixes of real providers, but made-up bodies. */
export const FAKE_GROQ_KEY = join('gs', 'k_', 'abcdefghijklmnopqrstuv');
export const FAKE_OPENAI_KEY = join('s', 'k-', 'proj-abcdefghijklmnop1234');
export const FAKE_GITHUB_TOKEN = join('gh', 'p_', 'abcdefghijklmnopqrstuvwxyz0123');
export const FAKE_AWS_KEY = join('AK', 'IA', 'ABCDEFGHIJKLMNOP');
