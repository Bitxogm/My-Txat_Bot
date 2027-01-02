// Mirrors the backend contract in docs/architecture.md ("API de chat").

/** GET /api/health. */
export interface HealthResponse {
  status: 'ok';
  ollama: 'up' | 'down';
  /** off: no index; reindex: a source was indexed with another embeddings model. */
  rag?: 'on' | 'off' | 'reindex';
}

/**
 * A RAG fragment a reply was sent (docs/specs/rag.md), for its [n] citations. Never its text.
 * For a correction, `path` is the id of the rated message.
 */
export interface RagSource {
  n: number;
  source: string;
  /** Name of the source for the user (its RAG_SOURCE_<NAME>_LABEL, or `source`). */
  label: string;
  visibility: string;
  path: string;
  heading: string;
  /** Public page of the fragment, or "". */
  url: string;
}

/** A model as the selector shows it. */
export interface ModelInfo {
  /** Its id: what the requests use. */
  name: string;
  /** Readable name given by the provider, only to show it; null if it has none. */
  label: string | null;
  size_bytes: number;
  family: string | null;
  parameter_size: string | null;
  quantization: string | null;
  /** Runs on a third-party service: messages leave the local network. */
  remote: boolean;
  /** Accepts images. */
  vision: boolean;
  /** "ollama" or the name of an OpenAI-compatible provider (groq, lmstudio...). */
  provider: string;
}

/** A provider that couldn't list its models. */
export interface UnavailableProvider {
  name: string;
  /** The reason, in words for the user. */
  message: string;
}

/** GET /api/models/on-cpu. */
export interface ModelsOnCpu {
  models: string[];
}

/** GET /api/models. */
export interface ModelsResponse {
  models: ModelInfo[];
  unavailable: UnavailableProvider[];
  default_model: string | null;
}

/** Who wrote a chat message. */
export type ChatRole = 'system' | 'user' | 'assistant';

/** A message of the stateless chat (/api/chat). */
export interface ChatMessage {
  role: ChatRole;
  content: string;
}

/** Body of POST /api/chat. */
export interface ChatRequest {
  model?: string;
  messages: ChatMessage[];
}

/**
 * Messages a reply wasn't sent whole, oldest first: how many went summarised and how many didn't
 * go at all (docs/specs/history-summary.md).
 */
export interface HistoryUse {
  summarized: number;
  dropped: number;
}

/** A run of old messages as a local model gets it. `text` is plain: never render it as Markdown. */
export interface HistorySummaryPart {
  first_message_id: number;
  last_message_id: number;
  messages: number;
  text: string;
  model: string;
  created_at: string;
}

/** GET /api/conversations/{id}/summary. */
export interface HistorySummary {
  /** HISTORY_SUMMARY: when off, the parts are kept but not sent. */
  enabled: boolean;
  parts: HistorySummaryPart[];
}

/** A finished streamed reply. */
export interface ChatResult {
  model: string;
  content: string;
  /** RAG fragments the reply was sent (the `sources` event); [] without them. */
  sources?: RagSource[];
  /** Id of the saved reply (persistent chat only). */
  messageId?: number | null;
  /** When it was saved (persistent chat only). */
  createdAt?: string | null;
  /** What it wasn't sent whole; null if it was sent every message. */
  context?: HistoryUse | null;
}

/** A username and its password, to sign up or sign in. */
export interface Credentials {
  username: string;
  password: string;
  /** Keeps the session after closing the browser. */
  remember: boolean;
}

/** GET /api/auth/status (public): whether anybody has signed up yet. */
export interface AuthStatusResponse {
  has_accounts: boolean;
}

/** An account and its recovery code. The server only sends the code this once. */
export interface RecoveryCodeResponse {
  username: string;
  recovery_code: string;
}

/** An open session of the user (a browser or an installed app). */
export interface UserSession {
  id: string;
  /** Browser and system, e.g. "Firefox en Linux". */
  device: string;
  created_at: string;
  last_used_at: string;
  /** The one of this browser. */
  current: boolean;
}

/** GET /api/auth/me. */
export interface MeResponse {
  id: string;
  username: string;
}

/** How a stored reply ended: finished, stopped by the user or failed. */
export type MessageStatus = 'done' | 'stopped' | 'error';

/** Snapshot of the personality a conversation was created with (read-only). */
export interface PersonalityRef {
  /** null if that personality has since been deleted. */
  id: string | null;
  name: string;
  icon: string | null;
}

/** A conversation as listed in the sidebar. */
export interface Conversation {
  id: string;
  title: string;
  model: string;
  created_at: string;
  updated_at: string;
  /** null for conversations created before personalities existed. */
  personality: PersonalityRef | null;
  /** The composer's "Conocimiento" switch: look up RAG fragments for its messages. */
  rag_enabled: boolean;
}

/** GET /api/conversations. */
export interface ConversationList {
  conversations: Conversation[];
}

/** Kind of an uploaded file, detected by content on the server. */
export type AttachmentKind = 'text' | 'pdf' | 'image';

/** A file as listed on a stored message. */
export interface MessageAttachment {
  id: string;
  filename: string;
  kind: AttachmentKind;
  size_bytes: number;
  /** Only part of its text reached the model. */
  truncated: boolean;
}

/** A file uploaded to a conversation; `sent: false` until a message carries it. */
export interface Attachment extends MessageAttachment {
  mime: string;
  sent: boolean;
  created_at: string;
}

/** GET /api/conversations/{id}/attachments. */
export interface AttachmentList {
  attachments: Attachment[];
}

/** 👍 (1) or 👎 (-1). */
export type FeedbackRating = 1 | -1;

/** Why a reply was rated 👎 (stable codes; labels in features/feedback). */
export type FeedbackReason =
  'incorrect' | 'wrong_command' | 'incomplete' | 'too_long' | 'off_personality' | 'other';

/** The rating of an assistant reply (ADR-024). 👍 carries no reasons or correction. */
export interface MessageFeedback {
  rating: FeedbackRating;
  reasons: FeedbackReason[];
  correction: string | null;
}

/** A rating with the copy of the turn taken when it was saved. */
export interface Feedback extends MessageFeedback {
  message_id: number;
  conversation_id: string;
  question: string;
  question_files: string[];
  answer: string;
  model: string;
  /** The reply predates per-reply models: this is the conversation's last model. */
  model_approximate: boolean;
  provider: string | null;
  personality: string | null;
  /** null = unknown. */
  base_prompt_version: string | null;
  created_at: string;
  updated_at: string;
}

/** GET /api/feedback: a page and the total matching. */
export interface FeedbackPage {
  items: Feedback[];
  total: number;
}

/** Filters of GET /api/feedback and its export; unset means any. */
export interface FeedbackFilters {
  rating?: FeedbackRating;
  model?: string;
  personality?: string;
  reason?: FeedbackReason;
  /** YYYY-MM-DD, UTC, inclusive. */
  from?: string;
  to?: string;
  conversation_id?: string;
}

/** A stored message of a conversation. */
export interface StoredMessage {
  id: number;
  role: ChatRole;
  content: string;
  status: MessageStatus;
  created_at: string;
  attachments: MessageAttachment[];
  /** Only on assistant replies that were rated. */
  feedback?: MessageFeedback | null;
  /** RAG fragments of an assistant reply; null for user messages and older replies. */
  sources?: RagSource[] | null;
  /** What an assistant reply wasn't sent whole; null if it was, or if it is an older reply. */
  context?: HistoryUse | null;
}

/** GET /api/conversations/{id}: the conversation with its messages. */
export interface ConversationDetail extends Conversation {
  messages: StoredMessage[];
}

/** A personality: built-in (read-only) or a user's copy. */
export interface Personality {
  id: string;
  name: string;
  /** lucide icon name, e.g. "flag". */
  icon: string;
  description: string;
  system_prompt: string;
  temperature: number | null;
  top_p: number | null;
  num_ctx: number | null;
  default_model: string | null;
  builtin: boolean;
  created_at: string;
  updated_at: string;
}

/** GET /api/personalities. */
export interface PersonalityList {
  personalities: Personality[];
}

/** Editable fields. null parameters mean "use the model's default". */
export interface PersonalityInput {
  name: string;
  icon: string;
  description: string;
  system_prompt: string;
  temperature: number | null;
  top_p: number | null;
  num_ctx: number | null;
  default_model: string | null;
}

/** Category of an OSINT source. */
export type OsintCategory =
  | 'breach'
  | 'username'
  | 'domain'
  | 'image'
  | 'code'
  | 'forum'
  | 'browser_fingerprint'
  | 'aggregator';

/** An OSINT source of the Auditor's catalog. */
export interface OsintSource {
  id: string;
  name: string;
  url: string;
  category: OsintCategory;
  description: string;
  requires_api_key: boolean;
  requires_payment: boolean;
  builtin: boolean;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

/** GET /api/osint-sources. */
export interface OsintSourceList {
  sources: OsintSource[];
}

/** Body to create or replace a custom OSINT source. */
export interface OsintSourceInput {
  name: string;
  url: string;
  category: OsintCategory;
  description: string;
  requires_api_key: boolean;
  requires_payment: boolean;
  is_active: boolean;
}

/** Category of a memory entry (ADR-025); the labels in Spanish live in features/memory. */
export type MemoryCategory = 'environment' | 'level' | 'preferences' | 'in_progress';

/** An entry of the user's persistent memory. */
export interface Memory {
  id: string;
  category: MemoryCategory;
  text: string;
  is_active: boolean;
  /** Set on "in progress" entries archived after 14 days without edits; editing revives them. */
  archived_at: string | null;
  created_at: string;
  updated_at: string;
}

/** Limits the server enforces on the memory. */
export interface MemoryLimits {
  max_active: number;
  max_chars: number;
  max_active_chars: number;
}

/** GET /api/memories: the entries, the limits and the cloud switch. */
export interface MemoryList {
  memories: Memory[];
  limits: MemoryLimits;
  /** Whether the memory also goes to cloud models (off by default). */
  send_to_remote: boolean;
}

/** Body of POST and PUT /api/memories (PUT is a full replacement). */
export interface MemoryInput {
  category: MemoryCategory;
  text: string;
  is_active: boolean;
}
