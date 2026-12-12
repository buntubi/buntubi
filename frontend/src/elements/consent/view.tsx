/** The default look of idp-consent. */
import { For, Show } from '@fluixi/core';
import { Alert } from '@fluixi-ui/alert';
import { Button } from '@fluixi-ui/button';
import { Avatar, AvatarFallback, AvatarImage } from '@fluixi-ui/avatar';
import { initials } from '@utilsbi/text';
import { viewToken } from '@buntubi/sdk/view';
import type { ConsentLogic } from './consent.js';

export const consentView = ({ answering, decide, error, label, pending, clientLogo, clientName, links, organization, scopes, userEmail, warning }: ConsentLogic) =>
  (
      <div class="idp-form idp-consent">
        <div class="idp-consent-app">
          {/* An app's logo is a rounded square, not a person's circle. */}
          <Avatar size="lg" aria-hidden="true" fx={{ borderRadius: 'var(--flx-ui-radius-lg)', flex: 'none' }}>
            {() => (clientLogo() ? <AvatarImage src={clientLogo()} alt="" /> : null)}
            <AvatarFallback>{() => initials(clientName())}</AvatarFallback>
          </Avatar>
          <p>
            <strong>{() => clientName()}</strong> {() => label().wants}
          </p>
        </div>
        {() => (warning() ? <Alert variant="warning" role="note">{warning()}</Alert> : null)}
        <ul class="idp-consent-scopes">
          <For each={scopes()}>{(scope) => <li data-scope={scope.id}>{scope.text}</li>}</For>
        </ul>
        <Show when={organization()}>
          <p class="idp-note idp-consent-organization">{() => label().forOrganization.replace('{organization}', organization())}</p>
        </Show>
        <Show when={links().length}>
          <p class="idp-consent-links">
            <For each={links()}>
              {(link) => (
                <a href={link.href} target="_blank" rel="noopener noreferrer">
                  {link.label}
                </a>
              )}
            </For>
          </p>
        </Show>
        <p class="idp-note">
          {() => label().signedInAs} <strong>{() => userEmail()}</strong>
        </p>
        {() => (error() ? <Alert variant="danger" class="idp-alert">{error()}</Alert> : null)}
        <div class="idp-actions">
          <Button type="button" variant="outline" size="lg" disabled={pending()} onPress={() => decide(false)}>
            {() => (pending() && answering() === false ? label().pending : label().deny)}
          </Button>
          <Button type="button" variant="solid" size="lg" disabled={pending()} onPress={() => decide(true)}>
            {() => (pending() && answering() === true ? label().pending : label().approve)}
          </Button>
        </div>
      </div>
    );

export const ConsentView = viewToken<ConsentLogic>('idp-consent', consentView);
