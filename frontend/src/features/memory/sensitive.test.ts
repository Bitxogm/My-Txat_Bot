import { describe, expect, it } from 'vitest';
import { sensitiveWarnings } from './sensitive';

const kinds = (text: string) => sensitiveWarnings(text).map((w) => w.kind);

describe('sensitiveWarnings', () => {
  it.each([
    'Uso Kali Linux / Ubuntu con zsh',
    'Web sólido; empezando con Active Directory',
    'seclists en /usr/share/seclists, wordlist rockyou.txt',
    'Prefiero comandos completos; uso Node.js y main.py',
    'Puerto 55555 con request-baskets a las 10:30',
    'Wordlists en /usr/share/seclists/Discovery/Web-Content/directory-list-2.3-medium.txt',
    'Uso /usr/share/wordlists/dirbuster/directorylistmediumversiontwo',
    'Explicaciones cortas, p.ej. con un ejemplo',
    'Configuro con config.toml y certificado.pem, os.path.join en Python',
  ])('nothing to warn about: %s', (text) => {
    expect(kinds(text)).toEqual([]);
  });

  it.each([
    'HTB Sau en 10.10.11.224',
    'Lab en fe80::1ff:fe23:4567:890a',
    'El objetivo es sau.htb',
    'El cliente es ejemplo.com',
  ])('IPs and domains get the soft notice: %s', (text) => {
    expect(kinds(text)).toEqual(['network']);
    expect(sensitiveWarnings(text)[0].message).toMatch(/laboratorio o CTF, adelante/);
  });

  // Fake tokens are assembled at run time so the repo's secret scanners (gitleaks, GitGuardian)
  // don't take these fixtures for real keys.
  const fake = (...parts: string[]) => parts.join('');
  it.each([
    'password=Summer2026!',
    'contraseña: hunter22',
    fake('mi clave de groq gs', 'k_', 'abcdefghijklmnopqrstuv'),
    fake('token s', 'k-', 'proj-abcdefghijklmnop1234'),
    fake('gh', 'p_', 'abcdefghijklmnopqrstuvwxyz0123'),
    fake('AK', 'IA', 'ABCDEFGHIJKLMNOP'),
    fake('ey', 'JhbGciOiJIUzI1NiJ9', '.', 'eyJzdWIiOiIxMjM0In0', '.', 'c2lnbmF0dXJlLXZhbHVl'),
  ])('secrets get the visible warning: %s', (text) => {
    expect(kinds(text)).toEqual(['secret']);
  });

  it.each([
    'hash 5f4dcc3b5aa765d61d8327deb882cf99',
    'cadena QWxhZGRpbjpvcGVuIHNlc2FtZUFsYWRkaW46b3Blbg1==',
    'flag HTB{n0t_s0_s3cr3t}',
  ])('long hex/base64 and flags look like a flag, a hash or a secret: %s', (text) => {
    expect(kinds(text)).toEqual(['opaque']);
    expect(sensitiveWarnings(text)[0].message).toBe(
      'Parece una flag, un hash o un secreto. Revisa que quieras guardarlo.',
    );
  });

  it('a secret and an IP give both warnings, the secret first', () => {
    expect(kinds('root:password=toor en 10.10.10.5')).toEqual(['secret', 'network']);
  });
});
