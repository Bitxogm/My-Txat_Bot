import { useState } from 'react';
import { ArchiveRestoreIcon, PencilIcon, PlusIcon, Trash2Icon } from 'lucide-react';
import { toast } from 'sonner';
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/components/ui/alert-dialog';
import { Button } from '@/components/ui/button';
import { Label } from '@/components/ui/label';
import { Switch } from '@/components/ui/switch';
import type { Memory, MemoryInput } from '@/lib/api';
import { cn } from '@/lib/utils';
import { categoryLabel, MEMORY_CATEGORIES } from './categories';
import { MemoryForm } from './memory-form';
import { useMemories, type UseMemories } from './use-memories';

/** Loads the memory only when the page is opened. */
export function MemoryPage() {
  const store = useMemories();
  return <MemoryView store={store} />;
}

type FormState = { mode: 'closed' } | { mode: 'create' } | { mode: 'edit'; memory: Memory };

const inUse = (m: Memory) => m.is_active && m.archived_at === null;

function inputOf(memory: Memory, changes: Partial<MemoryInput> = {}): MemoryInput {
  return { category: memory.category, text: memory.text, is_active: memory.is_active, ...changes };
}

/** The memory page (ADR-025): entries by category, limits, archive and the cloud switch. */
export function MemoryView({ store }: { store: UseMemories }) {
  const [form, setForm] = useState<FormState>({ mode: 'closed' });
  const [pendingDelete, setPendingDelete] = useState<Memory | null>(null);
  const active = store.memories.filter(inUse);
  const archived = store.memories.filter((m) => m.archived_at !== null);
  const activeChars = active.reduce((sum, m) => sum + m.text.length, 0);

  async function save(input: MemoryInput) {
    const id = form.mode === 'edit' ? form.memory.id : undefined;
    const result = await store.save(input, id);
    if (result.ok) toast.success(id ? 'Memoria guardada.' : 'Memoria añadida.');
    return result;
  }

  async function update(memory: Memory, changes: Partial<MemoryInput>) {
    const result = await store.save(inputOf(memory, changes), memory.id);
    if (!result.ok && result.message) toast.error(result.message);
  }

  async function confirmDelete() {
    if (!pendingDelete) return;
    const target = pendingDelete;
    setPendingDelete(null);
    if (await store.remove(target.id)) toast.success('Memoria eliminada.');
  }

  return (
    <div className="flex-1 overflow-y-auto">
      <div className="mx-auto flex w-full max-w-3xl flex-col gap-4 px-4 py-6">
        <div className="flex items-start justify-between gap-4">
          <div>
            <h2 className="font-heading text-lg font-semibold">Memoria</h2>
            <p className="text-muted-foreground text-sm">
              Lo que el modelo sabe de ti en cada conversación: tu entorno, tu nivel, cómo quieres
              las respuestas y el reto en curso. Nunca credenciales, flags ni datos de clientes o
              terceros.
            </p>
          </div>
          <Button onClick={() => setForm({ mode: 'create' })}>
            <PlusIcon />
            Añadir
          </Button>
        </div>

        <div className="flex items-start gap-3 rounded-lg border p-3">
          <Switch
            id="memory-to-remote"
            checked={store.sendToRemote}
            disabled={store.loading}
            onCheckedChange={(enabled) => void store.setSendToRemote(enabled)}
          />
          <div className="grid gap-0.5">
            <Label htmlFor="memory-to-remote">Enviar la memoria a modelos de la nube</Label>
            <p className="text-muted-foreground text-xs">
              {store.sendToRemote
                ? 'Activado: con un modelo de la nube (groq/…), tu memoria sale de tu red en cada mensaje.'
                : 'Desactivado: los modelos de la nube responden sin memoria. Los locales la reciben siempre.'}
            </p>
          </div>
        </div>

        {store.limits && (
          <p className="text-muted-foreground text-sm" role="status">
            Activas: {active.length} de {store.limits.max_active} · {activeChars} de{' '}
            {store.limits.max_active_chars} caracteres
          </p>
        )}

        {store.loading ? (
          <p className="text-muted-foreground text-sm">Cargando…</p>
        ) : (
          MEMORY_CATEGORIES.map((category) => {
            const entries = store.memories.filter(
              (m) => m.category === category.value && m.archived_at === null,
            );
            return (
              <section key={category.value} aria-labelledby={`memory-${category.value}`}>
                <h3 id={`memory-${category.value}`} className="mb-1 text-sm font-medium">
                  {category.label}
                </h3>
                {entries.length === 0 ? (
                  <p className="text-muted-foreground text-xs">{category.hint}</p>
                ) : (
                  <ul className="flex flex-col gap-1.5">
                    {entries.map((m) => (
                      <li
                        key={m.id}
                        className={cn(
                          'flex items-start gap-3 rounded-md border p-2',
                          !m.is_active && 'text-muted-foreground',
                        )}
                      >
                        <Switch
                          checked={m.is_active}
                          onCheckedChange={(on) => void update(m, { is_active: on })}
                          aria-label={`${m.is_active ? 'Desactivar' : 'Activar'} «${m.text}»`}
                          className="mt-0.5"
                        />
                        <span className="min-w-0 flex-1 text-sm break-words">{m.text}</span>
                        <span className="flex shrink-0 gap-1">
                          <Button
                            variant="ghost"
                            size="icon-sm"
                            onClick={() => setForm({ mode: 'edit', memory: m })}
                            aria-label={`Editar «${m.text}»`}
                          >
                            <PencilIcon />
                          </Button>
                          <Button
                            variant="ghost"
                            size="icon-sm"
                            onClick={() => setPendingDelete(m)}
                            aria-label={`Eliminar «${m.text}»`}
                          >
                            <Trash2Icon />
                          </Button>
                        </span>
                      </li>
                    ))}
                  </ul>
                )}
              </section>
            );
          })
        )}

        {archived.length > 0 && (
          <section aria-labelledby="memory-archived" className="border-t pt-4">
            <h3 id="memory-archived" className="text-sm font-medium">
              Archivadas
            </h3>
            <p className="text-muted-foreground mb-1 text-xs">
              Entradas de «En curso» sin editar en 14 días. No se envían al modelo.
            </p>
            <ul className="flex flex-col gap-1.5">
              {archived.map((m) => (
                <li
                  key={m.id}
                  className="text-muted-foreground flex items-start gap-3 rounded-md border p-2"
                >
                  <span className="min-w-0 flex-1 text-sm break-words">
                    {m.text} <span className="text-xs">({categoryLabel(m.category)})</span>
                  </span>
                  <span className="flex shrink-0 gap-1">
                    <Button
                      variant="ghost"
                      size="sm"
                      onClick={() => void update(m, { is_active: true })}
                      aria-label={`Reactivar «${m.text}»`}
                    >
                      <ArchiveRestoreIcon />
                      Reactivar
                    </Button>
                    <Button
                      variant="ghost"
                      size="icon-sm"
                      onClick={() => setPendingDelete(m)}
                      aria-label={`Eliminar «${m.text}»`}
                    >
                      <Trash2Icon />
                    </Button>
                  </span>
                </li>
              ))}
            </ul>
          </section>
        )}
      </div>

      <MemoryForm
        open={form.mode !== 'closed'}
        onOpenChange={(open) => {
          if (!open) setForm({ mode: 'closed' });
        }}
        editing={form.mode === 'edit'}
        initial={form.mode === 'edit' ? inputOf(form.memory) : undefined}
        onSave={save}
      />

      <AlertDialog
        open={pendingDelete !== null}
        onOpenChange={(open) => {
          if (!open) setPendingDelete(null);
        }}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>¿Eliminar la memoria?</AlertDialogTitle>
            <AlertDialogDescription>
              «{pendingDelete?.text}» dejará de enviarse al modelo. Las respuestas que ya la usaron
              la conservan en su registro.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancelar</AlertDialogCancel>
            <AlertDialogAction variant="destructive" onClick={() => void confirmDelete()}>
              Eliminar
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
