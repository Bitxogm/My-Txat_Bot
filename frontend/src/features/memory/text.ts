/** The server limit per entry; longer texts (e.g. from "Recordar") are trimmed to it. */
export const MEMORY_MAX_CHARS = 200;

/** Memories are one line: newlines (e.g. from a pasted message) become spaces. */
export function toMemoryText(text: string): string {
  return text.replace(/\s*[\r\n]+\s*/g, ' ').slice(0, MEMORY_MAX_CHARS);
}
