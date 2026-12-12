/**
 * Choices that act as soon as one is picked (an account, an organization), one row each:
 * fluixi-ui's Listbox, so the keyboard, the skin and the density all apply.
 */
import { For, Show } from '@fluixi/core';
import type { ComponentChild } from '@fluixi/dom';
import { Avatar, AvatarFallback, AvatarImage } from '@fluixi-ui/avatar';
import { Row, Stack } from '@fluixi-ui/layout';
import { Listbox, ListboxOption } from '@fluixi-ui/listbox';
import { Text } from '@fluixi-ui/text';

export interface Choice {
  id: string;
  title: string;
  /** A second line under the title. */
  detail?: string;
  /** A word at the end of the row: signed in, the person's role. */
  state?: string;
  picture?: string | null;
  /** Shown in the avatar when there is no picture. */
  initials: string;
}

export interface ChoiceListProps {
  label: string;
  choices: () => Choice[];
  /** The choice being acted on: every row waits. */
  busy: () => string | null;
  onChoose: (id: string) => void;
  /** A last row for a way that is not one of the choices (another account). */
  extra?: { id: string; title: () => string; onChoose: () => void };
}

const plus = (
  <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
    <path d="M12 5v14M5 12h14" />
  </svg>
);

export function ChoiceList(props: ChoiceListProps): ComponentChild {
  const pick = (values: string[]) => {
    const id = values[0];
    if (!id || props.busy() !== null) return;
    if (props.extra && id === props.extra.id) props.extra.onChoose();
    else props.onChoose(id);
  };
  return (
    // Full width: the inline Listbox is a narrow picker by default.
    <Listbox aria-label={props.label} value={null} onChange={pick} disabled={props.busy() !== null} fx={{ maxWidth: 'none', maxHeight: 'none' }}>
      <For each={props.choices()}>
        {(choice) => (
          <ListboxOption value={choice.id} textValue={choice.title} aria-busy={() => (props.busy() === choice.id ? 'true' : 'false')}>
            <Row gap={3} align="center" wrap={false} grow>
              <Avatar aria-hidden="true">
                <Show when={choice.picture}>
                  <AvatarImage src={choice.picture ?? ''} alt="" />
                </Show>
                <AvatarFallback>{choice.initials}</AvatarFallback>
              </Avatar>
              <Stack gap={0} fx={{ minWidth: 0, flex: 1 }}>
                <Text weight="semibold" ellipsis>
                  {choice.title}
                </Text>
                <Show when={choice.detail}>
                  <Text variant="caption" tone="muted" ellipsis>
                    {choice.detail}
                  </Text>
                </Show>
              </Stack>
              <Show when={choice.state}>
                <Text variant="caption" tone="muted">
                  {choice.state}
                </Text>
              </Show>
            </Row>
          </ListboxOption>
        )}
      </For>
      <Show when={props.extra}>
        {(extra: NonNullable<ChoiceListProps['extra']>) => (
          <ListboxOption value={extra.id} textValue={extra.title()}>
            <Row gap={3} align="center" wrap={false} grow>
              <Avatar aria-hidden="true">
                <AvatarFallback>{plus}</AvatarFallback>
              </Avatar>
              <Text weight="medium">{() => extra.title()}</Text>
            </Row>
          </ListboxOption>
        )}
      </Show>
    </Listbox>
  );
}
