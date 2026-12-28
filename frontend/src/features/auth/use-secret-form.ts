import { useRef, useState, type FormEvent } from 'react';
import { notifyError } from '@/lib/notify-error';
import { formMessage } from './rules';

interface Options<Field extends string> {
  /** What is wrong with each field, checked before sending. */
  validate: () => Partial<Record<Field, string | undefined>>;
  submit: () => Promise<void>;
  /** Empties the passwords and codes. Called after every attempt that reached the server. */
  clearSecrets: () => void;
  /** The field a server error is about, to show it there; undefined for the whole form. */
  fieldOf?: (code: string) => Field | undefined;
}

/**
 * The common part of the forms with passwords: checks, one request at a time, errors next to
 * their field (with the focus there) or in the form, and secrets that don't outlive the attempt.
 */
export function useSecretForm<Field extends string>(options: Options<Field>) {
  const [fieldErrors, setFieldErrors] = useState<Partial<Record<Field, string>>>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  // A ref, not state: two submits in the same tick would both see a stale `submitting`.
  const inFlight = useRef(false);

  function showFieldErrors(form: HTMLFormElement, errors: Partial<Record<Field, string>>) {
    setFieldErrors(errors);
    // The first one on the page, whatever the order of the object.
    for (const input of form.querySelectorAll('input')) {
      if (input.name in errors) {
        input.focus();
        break;
      }
    }
  }

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (inFlight.current) return;
    const form = event.currentTarget;
    setFormError(null);
    const errors = Object.fromEntries(
      Object.entries(options.validate()).filter(([, message]) => message),
    ) as Partial<Record<Field, string>>;
    if (Object.keys(errors).length > 0) {
      showFieldErrors(form, errors);
      return;
    }
    setFieldErrors({});
    inFlight.current = true;
    setSubmitting(true);
    try {
      await options.submit();
      options.clearSecrets();
    } catch (error) {
      options.clearSecrets();
      const message = formMessage(error);
      const field =
        error instanceof Error && 'code' in error
          ? options.fieldOf?.(String(error.code))
          : undefined;
      if (message === null) notifyError(error);
      else if (field) showFieldErrors(form, { [field]: message } as Record<Field, string>);
      else setFormError(message);
    } finally {
      inFlight.current = false;
      setSubmitting(false);
    }
  }

  return { fieldErrors, formError, submitting, onSubmit };
}
