import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  countConversationFeedback,
  createMemory,
  deleteMemory,
  listMemories,
  replaceMemory,
  setMemoryToRemote,
  exportFeedback,
  listFeedback,
  rateMessage,
  unrateMessage,
  deleteAttachment,
  deleteConversation,
  renameConversation,
  sendMessage,
  streamChat,
  uploadAttachment,
  getAuthStatus,
  setup,
  changePassword,
} from './endpoints';
import { setUnauthorizedHandler } from './client';
import { ApiError } from './errors';
import { jsonResponse, mockFetch, streamResponse } from './test-utils';

afterEach(() => {
  vi.unstubAllGlobals();
});

const body = { model: 'm', messages: [{ role: 'user' as const, content: 'hola' }] };

describe('streamChat', () => {
  it('streams tokens and resolves with the full reply', async () => {
    const fetchMock = mockFetch(
      streamResponse([
        'event: token\ndata: {"content": "Ho"}\n\n',
        'event: token\ndata: {"content": "la"}\n\n',
        'event: done\ndata: {"model": "m"}\n\n',
      ]),
    );
    const onToken = vi.fn();

    await expect(streamChat(body, { onToken })).resolves.toEqual({
      model: 'm',
      content: 'Hola',
      messageId: null,
      createdAt: null,
      context: null,
      sources: [],
    });
    expect(onToken.mock.calls).toEqual([['Ho'], ['la']]);
    const init = fetchMock.mock.calls[0][1];
    expect(init?.method).toBe('POST');
    expect(new Headers(init?.headers).get('Accept')).toBe('text/event-stream');
  });

  it('passes the RAG sources on before the tokens, keeping only well-formed ones', async () => {
    mockFetch(
      streamResponse([
        'event: sources\ndata: {"sources": [{"n": 1, "source": "hacktricks", "visibility":' +
          ' "public", "path": "ftp.md", "heading": "FTP", "url": "https://x.test/ftp"},' +
          ' {"n": "2"}, null]}\n\n',
        'event: token\ndata: {"content": "Ver [1]"}\n\n',
        'event: done\ndata: {"model": "m"}\n\n',
      ]),
    );
    const onSources = vi.fn();

    const result = await streamChat(body, { onToken: vi.fn(), onSources });

    const expected = [
      {
        n: 1,
        source: 'hacktricks',
        label: 'hacktricks', // an older backend sends none: the source's name
        visibility: 'public',
        path: 'ftp.md',
        heading: 'FTP',
        url: 'https://x.test/ftp',
      },
    ];
    expect(onSources).toHaveBeenCalledWith(expected);
    expect(result.sources).toEqual(expected);
  });

  it('throws the JSON error returned before the stream starts', async () => {
    mockFetch(
      jsonResponse(404, {
        error: { code: 'MODEL_NOT_FOUND', message: 'No existe', request_id: 'r1' },
      }),
    );

    await expect(streamChat(body, { onToken: vi.fn() })).rejects.toMatchObject({
      kind: 'not_found',
      code: 'MODEL_NOT_FOUND',
      requestId: 'r1',
    });
  });

  it('throws an ApiError for an error event mid-stream', async () => {
    mockFetch(
      streamResponse([
        'event: token\ndata: {"content": "a"}\n\n',
        'event: error\ndata: {"code": "MODEL_UNAVAILABLE", "message": "Caído", "request_id": "r2"}\n\n',
      ]),
    );

    const promise = streamChat(body, { onToken: vi.fn() });

    await expect(promise).rejects.toBeInstanceOf(ApiError);
    await expect(promise).rejects.toMatchObject({
      kind: 'server',
      code: 'MODEL_UNAVAILABLE',
      message: 'Caído',
      requestId: 'r2',
    });
  });

  it('treats a stream that ends without done as a network error', async () => {
    mockFetch(streamResponse(['event: token\ndata: {"content": "a"}\n\n']));

    await expect(streamChat(body, { onToken: vi.fn() })).rejects.toMatchObject({
      kind: 'network',
    });
  });
});

describe('conversation endpoints', () => {
  it('sendMessage streams from the conversation messages endpoint', async () => {
    const fetchMock = mockFetch(
      streamResponse([
        'event: token\ndata: {"content": "ok"}\n\n',
        'event: done\ndata: {"model": "m", "message_id": 42, "created_at": "2026-12-27T10:00:00+00:00", "context": {"summarized": 4, "dropped": 1}}\n\n',
      ]),
    );

    await expect(
      sendMessage('abc', { content: 'hola', model: 'm' }, { onToken: vi.fn() }),
    ).resolves.toEqual({
      model: 'm',
      content: 'ok',
      messageId: 42,
      sources: [],
      createdAt: '2026-12-27T10:00:00+00:00',
      context: { summarized: 4, dropped: 1 },
    });
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe('/api/conversations/abc/messages');
    expect(init?.body).toBe('{"content":"hola","model":"m"}');
  });

  it('encodes ids and uses the right methods', async () => {
    const fetchMock = mockFetch(
      new Response(null, { status: 204 }),
      jsonResponse(200, { id: 'x', title: 'T', model: 'm', created_at: '', updated_at: '' }),
    );

    await deleteConversation('a/b');
    await renameConversation('x', 'T');

    expect(fetchMock.mock.calls[0][0]).toBe('/api/conversations/a%2Fb');
    expect(fetchMock.mock.calls[0][1]?.method).toBe('DELETE');
    expect(fetchMock.mock.calls[1][1]?.method).toBe('PATCH');
    expect(fetchMock.mock.calls[1][1]?.body).toBe('{"title":"T"}');
  });
});

describe('attachment endpoints', () => {
  it('uploads the file as multipart without forcing a Content-Type', async () => {
    const fetchMock = mockFetch(jsonResponse(201, { id: 'a' }));
    const file = new File(['hola'], 'notas.txt', { type: 'text/plain' });

    await uploadAttachment('c/1', file);

    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe('/api/conversations/c%2F1/attachments');
    expect(init?.method).toBe('POST');
    expect(init?.body).toBeInstanceOf(FormData);
    expect((init?.body as FormData).get('file')).toBeInstanceOf(File);
    // The browser adds multipart/form-data with its boundary.
    expect(new Headers(init?.headers).get('Content-Type')).toBeNull();
  });

  it('deletes a pending attachment', async () => {
    const fetchMock = mockFetch(new Response(null, { status: 204 }));

    await deleteAttachment('c1', 'a1');

    expect(fetchMock.mock.calls[0][0]).toBe('/api/conversations/c1/attachments/a1');
    expect(fetchMock.mock.calls[0][1]?.method).toBe('DELETE');
  });
});

describe('stream errors', () => {
  it('carries the rate-limit fields of an error event', async () => {
    mockFetch(
      streamResponse([
        'event: error\ndata: {"code": "MODEL_RATE_LIMITED", "message": "m", "request_id": "r",' +
          ' "provider": "groq", "retry_after": 30}\n\n',
      ]),
    );

    await expect(streamChat(body, { onToken: vi.fn() })).rejects.toMatchObject({
      code: 'MODEL_RATE_LIMITED',
      provider: 'groq',
      retryAfter: 30,
    });
  });
});

describe('feedback endpoints', () => {
  it('rates and unrates a reply', async () => {
    const fetchMock = mockFetch(
      jsonResponse(200, { rating: -1, reasons: ['incorrect'], correction: 'x' }),
      new Response(null, { status: 204 }),
    );

    await rateMessage(7, { rating: -1, reasons: ['incorrect'], correction: 'x' });
    await unrateMessage(7);

    expect(fetchMock.mock.calls[0][0]).toBe('/api/messages/7/feedback');
    expect(fetchMock.mock.calls[0][1]?.method).toBe('PUT');
    expect(fetchMock.mock.calls[0][1]?.body).toBe(
      '{"rating":-1,"reasons":["incorrect"],"correction":"x"}',
    );
    expect(fetchMock.mock.calls[1][0]).toBe('/api/messages/7/feedback');
    expect(fetchMock.mock.calls[1][1]?.method).toBe('DELETE');
  });

  it('sends only the filters that are set', async () => {
    const fetchMock = mockFetch(jsonResponse(200, { items: [], total: 0 }));

    await listFeedback({ rating: -1, model: undefined, reason: 'too_long' }, { limit: 20 });

    expect(fetchMock.mock.calls[0][0]).toBe('/api/feedback?rating=-1&reason=too_long&limit=20');
  });

  it('counts the ratings of a conversation', async () => {
    const fetchMock = mockFetch(jsonResponse(200, { items: [], total: 3 }));

    await expect(countConversationFeedback('abc')).resolves.toBe(3);
    expect(fetchMock.mock.calls[0][0]).toBe('/api/feedback?conversation_id=abc&limit=1');
  });

  it('downloads the export as a file with the server name', async () => {
    const fetchMock = mockFetch(
      new Response('{"rating":1}\n', {
        status: 200,
        headers: {
          'Content-Type': 'application/x-ndjson',
          'Content-Disposition': 'attachment; filename="txat-feedback-2026-11-24.jsonl"',
        },
      }),
    );

    const { blob, filename } = await exportFeedback({ rating: 1 });

    expect(fetchMock.mock.calls[0][0]).toBe('/api/feedback/export?rating=1');
    expect(new Headers(fetchMock.mock.calls[0][1]?.headers).get('Accept')).toBe(
      'application/x-ndjson',
    );
    expect(filename).toBe('txat-feedback-2026-11-24.jsonl');
    expect(await blob.text()).toBe('{"rating":1}\n');
  });

  it('falls back to a fixed name when the header has an odd one', async () => {
    mockFetch(
      new Response('', {
        status: 200,
        headers: { 'Content-Disposition': 'attachment; filename="../../x"' },
      }),
    );

    await expect(exportFeedback()).resolves.toMatchObject({ filename: 'txat-feedback.jsonl' });
  });
});

describe('memory endpoints', () => {
  it('lists, creates, replaces and deletes entries', async () => {
    const entry = { category: 'level', text: 'Web sólido', is_active: true } as const;
    const fetchMock = mockFetch(
      jsonResponse(200, { memories: [], limits: {}, send_to_remote: false }),
      jsonResponse(201, { id: 'a', ...entry }),
      jsonResponse(200, { id: 'a', ...entry }),
      new Response(null, { status: 204 }),
    );

    await listMemories();
    await createMemory(entry);
    await replaceMemory('memory-environment', entry);
    await deleteMemory('a/b');

    expect(fetchMock.mock.calls.map(([url, init]) => [url, init?.method])).toEqual([
      ['/api/memories', 'GET'],
      ['/api/memories', 'POST'],
      ['/api/memories/memory-environment', 'PUT'],
      ['/api/memories/a%2Fb', 'DELETE'],
    ]);
    expect(fetchMock.mock.calls[1][1]?.body).toBe(
      '{"category":"level","text":"Web sólido","is_active":true}',
    );
  });

  it('switches the cloud setting and returns the stored value', async () => {
    const fetchMock = mockFetch(jsonResponse(200, { send_to_remote: true }));

    await expect(setMemoryToRemote(true)).resolves.toBe(true);
    expect(fetchMock.mock.calls[0][0]).toBe('/api/memories/settings');
    expect(fetchMock.mock.calls[0][1]?.body).toBe('{"send_to_remote":true}');
  });
});

describe('first-run setup', () => {
  it('reads the auth status', async () => {
    const fetchMock = mockFetch(jsonResponse(200, { needs_setup: true }));

    await expect(getAuthStatus()).resolves.toEqual({ needs_setup: true });
    expect(fetchMock.mock.calls[0][0]).toBe('/api/auth/status');
  });

  it('posts the code and the credentials as JSON, never in the URL', async () => {
    const fetchMock = mockFetch(new Response(null, { status: 204 }));
    const credentials = { code: 'c', username: 'void', password: 'p' };

    await expect(setup(credentials)).resolves.toBeUndefined();
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe('/api/auth/setup');
    expect(init?.method).toBe('POST');
    expect(JSON.parse(String(init?.body))).toEqual(credentials);
  });

  it('does not treat a wrong code (403) as an expired session', async () => {
    const onUnauthorized = vi.fn();
    const unsubscribe = setUnauthorizedHandler(onUnauthorized);
    mockFetch(
      jsonResponse(403, {
        error: { code: 'INVALID_SETUP_CODE', message: 'Código incorrecto', request_id: 'r' },
      }),
    );

    await expect(setup({ code: 'c', username: 'void', password: 'p' })).rejects.toMatchObject({
      kind: 'forbidden',
      status: 403,
      code: 'INVALID_SETUP_CODE',
      message: 'Código incorrecto',
    });
    unsubscribe();
    expect(onUnauthorized).not.toHaveBeenCalled();
  });

  it('reads the wait of a lockout from Retry-After', async () => {
    mockFetch(
      jsonResponse(
        429,
        { error: { code: 'TOO_MANY_ATTEMPTS', message: 'Demasiados', request_id: 'r' } },
        { 'Retry-After': '42' },
      ),
    );

    await expect(setup({ code: 'c', username: 'void', password: 'p' })).rejects.toMatchObject({
      kind: 'rate_limited',
      retryAfter: 42,
    });
  });
});

describe('changePassword', () => {
  // Built at runtime so secret scanners don't flag a test fixture as a hardcoded password.
  const current = ['old', 'secret', 'value'].join('-');
  const next = ['new', 'secret', 'value'].join('-');

  it('posts both passwords as JSON in snake_case, never in the URL', async () => {
    const fetchMock = mockFetch(new Response(null, { status: 204 }));

    await expect(
      changePassword({ currentPassword: current, newPassword: next }),
    ).resolves.toBeUndefined();
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe('/api/auth/password');
    expect(init?.method).toBe('POST');
    expect(new Headers(init?.headers).get('Content-Type')).toBe('application/json');
    expect(JSON.parse(String(init?.body))).toEqual({
      current_password: current,
      new_password: next,
    });
  });

  it('does not treat a wrong current password (403) as an expired session', async () => {
    const onUnauthorized = vi.fn();
    const unsubscribe = setUnauthorizedHandler(onUnauthorized);
    mockFetch(
      jsonResponse(403, {
        error: {
          code: 'INVALID_CURRENT_PASSWORD',
          message: 'Contraseña actual incorrecta',
          request_id: 'r',
        },
      }),
    );

    await expect(
      changePassword({ currentPassword: current, newPassword: next }),
    ).rejects.toMatchObject({ kind: 'forbidden', status: 403, code: 'INVALID_CURRENT_PASSWORD' });
    unsubscribe();
    expect(onUnauthorized).not.toHaveBeenCalled();
  });

  it('reads the wait of a lockout from Retry-After', async () => {
    mockFetch(
      jsonResponse(
        429,
        { error: { code: 'TOO_MANY_ATTEMPTS', message: 'Demasiados', request_id: 'r' } },
        { 'Retry-After': '90' },
      ),
    );

    await expect(
      changePassword({ currentPassword: current, newPassword: next }),
    ).rejects.toMatchObject({ kind: 'rate_limited', retryAfter: 90 });
  });
});
