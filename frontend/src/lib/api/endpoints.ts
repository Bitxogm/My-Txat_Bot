import { API_BASE, networkError, rateLimitFields, request, send } from './client';
import { ApiError, fallbackMessage, isAbortError } from './errors';
import { readSse } from './sse';
import type {
  Attachment,
  AttachmentList,
  AuthStatusResponse,
  ChatRequest,
  ChatResult,
  Conversation,
  ConversationDetail,
  ConversationList,
  Credentials,
  Feedback,
  FeedbackFilters,
  FeedbackPage,
  HealthResponse,
  HistorySummary,
  HistoryUse,
  MeResponse,
  Memory,
  MemoryInput,
  MemoryList,
  MessageFeedback,
  ModelsOnCpu,
  ModelsResponse,
  OsintCategory,
  OsintSource,
  OsintSourceInput,
  OsintSourceList,
  Personality,
  PersonalityInput,
  PersonalityList,
  RagSource,
  RecoveryCodeResponse,
  UserSession,
} from './types';

/** Whether the backend and Ollama are up (no session needed). */
export function getHealth(signal?: AbortSignal): Promise<HealthResponse> {
  return request<HealthResponse>('/health', { signal });
}

/** Whether there is any account (public). */
export function getAuthStatus(signal?: AbortSignal): Promise<AuthStatusResponse> {
  return request<AuthStatusResponse>('/auth/status', { signal });
}

/**
 * Create an account and enter: the server sets the httpOnly session cookie. Errors: 409
 * USERNAME_TAKEN, 422 VALIDATION_ERROR and 429 TOO_MANY_SIGN_UPS.
 */
export function signUp(credentials: Credentials): Promise<RecoveryCodeResponse> {
  return request<RecoveryCodeResponse>('/auth/sign-up', { method: 'POST', body: credentials });
}

/** Enter; the server sets the httpOnly session cookie. Errors: 401 INVALID_CREDENTIALS and 429. */
export async function signIn(credentials: Credentials): Promise<void> {
  await send('/auth/sign-in', { method: 'POST', body: credentials });
}

/**
 * Set a new password with the recovery code and enter. The code works once: the answer has the
 * next one. Errors: 403 INVALID_RECOVERY_CODE, 422 and 429 TOO_MANY_ATTEMPTS.
 */
export function recoverAccount(
  username: string,
  recoveryCode: string,
  newPassword: string,
): Promise<RecoveryCodeResponse> {
  return request<RecoveryCodeResponse>('/auth/recover', {
    method: 'POST',
    body: { username, recovery_code: recoveryCode, new_password: newPassword },
  });
}

/**
 * Change the password. The server renews the cookie, so this session stays open, and closes every
 * other one. Errors: 403 INVALID_CURRENT_PASSWORD (never a 401, so it doesn't count as an expired
 * session), 409, 422 and 429 TOO_MANY_ATTEMPTS (wait in `retryAfter`).
 */
export async function changePassword(currentPassword: string, newPassword: string): Promise<void> {
  await send('/auth/password', {
    method: 'POST',
    body: { current_password: currentPassword, new_password: newPassword },
  });
}

/** Replace the recovery code, confirming the password. Same errors as `changePassword`. */
export function replaceRecoveryCode(currentPassword: string): Promise<RecoveryCodeResponse> {
  return request<RecoveryCodeResponse>('/auth/recovery-code', {
    method: 'POST',
    body: { current_password: currentPassword },
  });
}

/** The open sessions of the user, most recently used first. */
export async function listSessions(signal?: AbortSignal): Promise<UserSession[]> {
  return (await request<{ sessions: UserSession[] }>('/auth/sessions', { signal })).sessions;
}

/** Close one session of the user. 404 SESSION_NOT_FOUND if it was already closed. */
export async function closeSession(id: string): Promise<void> {
  await send(`/auth/sessions/${encodeURIComponent(id)}`, { method: 'DELETE' });
}

/** Close every session of the user but this one. */
export async function closeOtherSessions(): Promise<void> {
  await send('/auth/sessions', { method: 'DELETE' });
}

/** Close this session; the server clears its cookie. */
export async function signOut(): Promise<void> {
  await send('/auth/sign-out', { method: 'POST' });
}

/** The signed-in user, or a 401 ApiError without a session. */
export function getMe(signal?: AbortSignal): Promise<MeResponse> {
  return request<MeResponse>('/auth/me', { signal });
}

/** Models of every provider and the default one. */
export function listModels(signal?: AbortSignal): Promise<ModelsResponse> {
  return request<ModelsResponse>('/models', { signal });
}

/** Ollama's models in memory that don't use the GPU at all. */
export function listModelsOnCpu(signal?: AbortSignal): Promise<ModelsOnCpu> {
  return request<ModelsOnCpu>('/models/on-cpu', { signal });
}

/** Callbacks of a streamed reply: each text chunk, and an AbortSignal to stop it. */
export interface StreamChatOptions {
  onToken: (content: string) => void;
  /** The RAG fragments of the reply, before its first token (persistent chat only). */
  onSources?: (sources: RagSource[]) => void;
  signal?: AbortSignal;
}

function parseData(data: string): Record<string, unknown> {
  try {
    const parsed: unknown = JSON.parse(data);
    if (typeof parsed === 'object' && parsed !== null) return parsed as Record<string, unknown>;
  } catch {
    // handled below
  }
  return {};
}

function asString(value: unknown): string | null {
  return typeof value === 'string' ? value : null;
}

function parseHistoryUse(value: unknown): HistoryUse | null {
  if (typeof value !== 'object' || value === null) return null;
  const { summarized, dropped } = value as Record<string, unknown>;
  return typeof summarized === 'number' && typeof dropped === 'number'
    ? { summarized, dropped }
    : null;
}

/** The `sources` event's list, keeping only well-formed entries (the server's own data). */
export function parseSources(value: unknown): RagSource[] {
  if (!Array.isArray(value)) return [];
  return value.flatMap((item: unknown) => {
    if (typeof item !== 'object' || item === null) return [];
    const s = item as Record<string, unknown>;
    if (typeof s.n !== 'number' || !Number.isInteger(s.n) || s.n < 1) return [];
    return [
      {
        n: s.n,
        source: asString(s.source) ?? '',
        label: asString(s.label) ?? asString(s.source) ?? '',
        visibility: asString(s.visibility) ?? 'local',
        path: asString(s.path) ?? '',
        heading: asString(s.heading) ?? '',
        url: asString(s.url) ?? '',
      },
    ];
  });
}

async function streamReply(
  path: string,
  body: unknown,
  fallbackModel: string,
  { onToken, onSources, signal }: StreamChatOptions,
): Promise<ChatResult> {
  const response = await send(path, {
    method: 'POST',
    body,
    signal,
    accept: 'text/event-stream',
  });
  if (!response.body) throw networkError();

  let content = '';
  let sources: RagSource[] = [];
  try {
    for await (const { event, data } of readSse(response.body)) {
      const payload = parseData(data);
      if (event === 'sources') {
        sources = parseSources(payload.sources);
        onSources?.(sources);
      } else if (event === 'token') {
        const token = asString(payload.content) ?? '';
        content += token;
        onToken(token);
      } else if (event === 'done') {
        const messageId = typeof payload.message_id === 'number' ? payload.message_id : null;
        return {
          model: asString(payload.model) ?? fallbackModel,
          content,
          messageId,
          sources,
          createdAt: asString(payload.created_at),
          context: parseHistoryUse(payload.context),
        };
      } else if (event === 'error') {
        throw new ApiError({
          kind: 'server',
          status: null,
          code: asString(payload.code) ?? 'STREAM_ERROR',
          message: asString(payload.message) ?? fallbackMessage('server'),
          requestId: asString(payload.request_id),
          ...rateLimitFields(payload),
        });
      }
    }
  } catch (error) {
    if (error instanceof ApiError || isAbortError(error)) throw error;
    throw networkError();
  }
  // The stream ended without `done`: the connection was cut.
  throw networkError();
}

/**
 * Stateless chat: streams a reply to the whole history sent by the client. Calls onToken per
 * chunk and resolves with the full reply on `done`. Throws ApiError (HTTP error before the
 * stream, `error` event, or a cut connection) or the AbortError from `signal`.
 */
export function streamChat(body: ChatRequest, options: StreamChatOptions): Promise<ChatResult> {
  return streamReply('/chat', body, body.model ?? '', options);
}

/** Saved conversations with at least one message (drafts are hidden), newest first. */
export function listConversations(signal?: AbortSignal): Promise<ConversationList> {
  return request<ConversationList>('/conversations', { signal });
}

/** Create a conversation (a draft until its first message) with a model and personality. */
export function createConversation(body: {
  model?: string;
  personality_id?: string;
}): Promise<Conversation> {
  return request<Conversation>('/conversations', { method: 'POST', body });
}

/** A conversation with its messages, their files and their ratings. */
export function getConversation(id: string, signal?: AbortSignal): Promise<ConversationDetail> {
  return request<ConversationDetail>(`/conversations/${encodeURIComponent(id)}`, { signal });
}

/** Rename a conversation. */
export function renameConversation(id: string, title: string): Promise<Conversation> {
  return request<Conversation>(`/conversations/${encodeURIComponent(id)}`, {
    method: 'PATCH',
    body: { title },
  });
}

/** Turn the RAG ("Conocimiento") on or off for a conversation. */
export function setConversationRag(id: string, enabled: boolean): Promise<Conversation> {
  return request<Conversation>(`/conversations/${encodeURIComponent(id)}`, {
    method: 'PATCH',
    body: { rag_enabled: enabled },
  });
}

/** Change the personality of a draft (no message yet, ADR-022); 409 PERSONALITY_LOCKED after. */
export function setConversationPersonality(
  id: string,
  personalityId: string,
): Promise<Conversation> {
  return request<Conversation>(`/conversations/${encodeURIComponent(id)}`, {
    method: 'PATCH',
    body: { personality_id: personalityId },
  });
}

/** Delete a conversation with its messages, files and ratings. */
export async function deleteConversation(id: string): Promise<void> {
  await send(`/conversations/${encodeURIComponent(id)}`, { method: 'DELETE' });
}

/** The summary of a conversation's oldest messages, as it is now. */
export function getHistorySummary(id: string, signal?: AbortSignal): Promise<HistorySummary> {
  return request<HistorySummary>(`/conversations/${encodeURIComponent(id)}/summary`, { signal });
}

/** Discard that summary; the messages stay. It is written again after a later reply. */
export async function discardHistorySummary(id: string): Promise<void> {
  await send(`/conversations/${encodeURIComponent(id)}/summary`, { method: 'DELETE' });
}

/** Persistent chat: the server stores the turn and builds the history. Same events as streamChat. */
export function sendMessage(
  id: string,
  body: { content: string; model?: string; attachment_ids?: string[] },
  options: StreamChatOptions,
): Promise<ChatResult> {
  return streamReply(
    `/conversations/${encodeURIComponent(id)}/messages`,
    body,
    body.model ?? '',
    options,
  );
}

function attachmentsPath(conversationId: string): string {
  return `/conversations/${encodeURIComponent(conversationId)}/attachments`;
}

/** Uploads one file to a conversation; it stays pending until a message sends it. */
export function uploadAttachment(
  conversationId: string,
  file: File,
  signal?: AbortSignal,
): Promise<Attachment> {
  const form = new FormData();
  form.append('file', file, file.name);
  return request<Attachment>(attachmentsPath(conversationId), {
    method: 'POST',
    body: form,
    signal,
  });
}

/** Files of a conversation: sent and pending. */
export function listAttachments(
  conversationId: string,
  signal?: AbortSignal,
): Promise<AttachmentList> {
  return request<AttachmentList>(attachmentsPath(conversationId), { signal });
}

/**
 * Address of an image attachment (re-encoded by the server) for an <img> or a link. Images only;
 * the browser sends the session cookie because it is same-origin.
 */
export function attachmentContentUrl(conversationId: string, id: string): string {
  return `${API_BASE}${attachmentsPath(conversationId)}/${encodeURIComponent(id)}/content`;
}

/** Removes a file not sent yet. */
export async function deleteAttachment(conversationId: string, id: string): Promise<void> {
  await send(`${attachmentsPath(conversationId)}/${encodeURIComponent(id)}`, {
    method: 'DELETE',
  });
}

/** Built-in personalities first, then the user's copies. */
export function listPersonalities(signal?: AbortSignal): Promise<PersonalityList> {
  return request<PersonalityList>('/personalities', { signal });
}

/** Create an editable personality. */
export function createPersonality(body: PersonalityInput): Promise<Personality> {
  return request<Personality>('/personalities', { method: 'POST', body });
}

/** Edit a copy (built-ins answer 403). */
export function updatePersonality(
  id: string,
  body: Partial<PersonalityInput>,
): Promise<Personality> {
  return request<Personality>(`/personalities/${encodeURIComponent(id)}`, {
    method: 'PATCH',
    body,
  });
}

/** Delete a copy (built-ins answer 403). */
export async function deletePersonality(id: string): Promise<void> {
  await send(`/personalities/${encodeURIComponent(id)}`, { method: 'DELETE' });
}

/** Copy any personality as an editable one. */
export function duplicatePersonality(id: string): Promise<Personality> {
  return request<Personality>(`/personalities/${encodeURIComponent(id)}/duplicate`, {
    method: 'POST',
  });
}

/** The OSINT catalog, optionally one category. */
export function listOsintSources(
  category?: OsintCategory,
  signal?: AbortSignal,
): Promise<OsintSourceList> {
  const query = category ? `?category=${encodeURIComponent(category)}` : '';
  return request<OsintSourceList>(`/osint-sources${query}`, { signal });
}

/** Add a custom OSINT source. */
export function createOsintSource(body: OsintSourceInput): Promise<OsintSource> {
  return request<OsintSource>('/osint-sources', { method: 'POST', body });
}

/** Full replacement. On a built-in only `is_active` may differ from the stored values. */
export function replaceOsintSource(id: string, body: OsintSourceInput): Promise<OsintSource> {
  return request<OsintSource>(`/osint-sources/${encodeURIComponent(id)}`, {
    method: 'PUT',
    body,
  });
}

/** Switch an OSINT source on or off (built-ins too). */
export function toggleOsintSource(id: string): Promise<OsintSource> {
  return request<OsintSource>(`/osint-sources/${encodeURIComponent(id)}/toggle`, {
    method: 'POST',
  });
}

/** Delete a custom OSINT source. */
export async function deleteOsintSource(id: string): Promise<void> {
  await send(`/osint-sources/${encodeURIComponent(id)}`, { method: 'DELETE' });
}

/** Create or replace the rating of an assistant reply. */
export function rateMessage(messageId: number, body: MessageFeedback): Promise<Feedback> {
  return request<Feedback>(`/messages/${messageId}/feedback`, { method: 'PUT', body });
}

/** Remove the rating of a reply. */
export async function unrateMessage(messageId: number): Promise<void> {
  await send(`/messages/${messageId}/feedback`, { method: 'DELETE' });
}

function feedbackQuery(filters: FeedbackFilters, extra: Record<string, number> = {}): string {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries({ ...filters, ...extra })) {
    if (value !== undefined && value !== '') params.set(key, String(value));
  }
  const query = params.toString();
  return query ? `?${query}` : '';
}

/** Ratings matching the filters, newest first, a page at a time. */
export function listFeedback(
  filters: FeedbackFilters = {},
  page: { limit?: number; offset?: number } = {},
  signal?: AbortSignal,
): Promise<FeedbackPage> {
  return request<FeedbackPage>(`/feedback${feedbackQuery(filters, page)}`, { signal });
}

/** How many ratings a conversation has (they go with it when it is deleted). */
export async function countConversationFeedback(
  conversationId: string,
  signal?: AbortSignal,
): Promise<number> {
  const page = await listFeedback({ conversation_id: conversationId }, { limit: 1 }, signal);
  return page.total;
}

/** The JSONL export as a file for the browser, with the server's file name. */
export interface FeedbackExport {
  blob: Blob;
  filename: string;
}

const EXPORT_FILENAME = /filename="([\w.-]+)"/;

/** The matching ratings as a JSONL file (docs/feedback-export.md), to hand to the browser. */
export async function exportFeedback(filters: FeedbackFilters = {}): Promise<FeedbackExport> {
  const response = await send(`/feedback/export${feedbackQuery(filters)}`, {
    accept: 'application/x-ndjson',
  });
  const match = EXPORT_FILENAME.exec(response.headers.get('Content-Disposition') ?? '');
  return { blob: await response.blob(), filename: match?.[1] ?? 'txat-feedback.jsonl' };
}

/** The user's memory entries, the server limits and the cloud switch (ADR-025). */
export function listMemories(signal?: AbortSignal): Promise<MemoryList> {
  return request<MemoryList>('/memories', { signal });
}

/** Create an entry; 409 MEMORY_LIMIT past the active limits. */
export function createMemory(body: MemoryInput): Promise<Memory> {
  return request<Memory>('/memories', { method: 'POST', body });
}

/** Full replacement; also takes an archived entry out of the archive. */
export function replaceMemory(id: string, body: MemoryInput): Promise<Memory> {
  return request<Memory>(`/memories/${encodeURIComponent(id)}`, { method: 'PUT', body });
}

/** Delete an entry; replies that used it keep their copy (ADR-025). */
export async function deleteMemory(id: string): Promise<void> {
  await send(`/memories/${encodeURIComponent(id)}`, { method: 'DELETE' });
}

/** Whether the memory is also sent to cloud models. Returns the stored value. */
export async function setMemoryToRemote(enabled: boolean): Promise<boolean> {
  const saved = await request<{ send_to_remote: boolean }>('/memories/settings', {
    method: 'PUT',
    body: { send_to_remote: enabled },
  });
  return saved.send_to_remote;
}

/** Whether private RAG sources (the corrections) also go to cloud models (off by default). */
export async function getRagPrivateToRemote(signal?: AbortSignal): Promise<boolean> {
  const saved = await request<{ send_private_to_remote: boolean }>('/feedback/rag-settings', {
    signal,
  });
  return saved.send_private_to_remote;
}

/** Turn sending the private RAG sources to cloud models on or off; resolves with the saved value. */
export async function setRagPrivateToRemote(enabled: boolean): Promise<boolean> {
  const saved = await request<{ send_private_to_remote: boolean }>('/feedback/rag-settings', {
    method: 'PUT',
    body: { send_private_to_remote: enabled },
  });
  return saved.send_private_to_remote;
}
