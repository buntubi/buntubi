/** The default look of idp-mfa-verify. */
import { Show } from '@fluixi/core';
import { Alert } from '@fluixi-ui/alert';
import { PinInput } from '@fluixi-ui/pin-input';
import { Input } from '@fluixi-ui/input';
import { Button } from '@fluixi-ui/button';
import { viewToken } from '@buntubi/sdk/view';
import type { MfaVerifyLogic } from './mfa-verify.js';

export const mfaVerifyView = ({ askPasskey, backup, canPasskey, code, hasCode, label, passkey, pending, problem, submit, toggle }: MfaVerifyLogic) =>
  (
      <form
        class="idp-form"
        novalidate
        onSubmit={(event: SubmitEvent) => {
          event.preventDefault();
          if (hasCode()) submit();
        }}
      >
        <Show
          when={hasCode()}
          fallback={
            <>
              <p class="idp-note">{() => (canPasskey() ? label().passkeyIntro : label().passkeyUnavailable)}</p>
              {() => (passkey.error() ? <Alert variant="danger" class="idp-alert">{passkey.error()}</Alert> : null)}
              <Show when={canPasskey()}>
                <Button type="button" variant="solid" size="lg" data-part="passkey" disabled={passkey.pending()} onPress={askPasskey}>
                  {() => (passkey.pending() ? label().passkeyPending : label().usePasskey)}
                </Button>
              </Show>
            </>
          }
        >
          <p class="idp-note">{() => (backup() ? label().backupIntro : label().intro)}</p>
          {() => (problem() ? <Alert variant="danger" class="idp-alert">{problem()}</Alert> : null)}
          <Show
            when={backup()}
            fallback={
              <PinInput
                class="idp-code"
                length={6}
                otp
                aria-label={label().code}
                value={code()}
                onValueChange={(value: string) => code.set(value)}
                onComplete={submit}
              />
            }
          >
            {() => (
              <Input
                name="backup_code"
                autocomplete="off"
                aria-label={label().backupCode}
                placeholder="XXXX-XXXX"
                value={code()}
                onInput={(event: InputEvent) => code.set((event.currentTarget as HTMLInputElement).value)}
              />
            )}
          </Show>
          <Button type="submit" variant="solid" size="lg" data-part="submit" disabled={pending()}>
            {() => (pending() ? label().pending : label().submit)}
          </Button>
          <Show when={canPasskey()}>
            <Button type="button" variant="outline" tone="neutral" size="lg" data-part="passkey" disabled={passkey.pending()} onPress={askPasskey}>
              {() => (passkey.pending() ? label().passkeyPending : label().usePasskey)}
            </Button>
          </Show>
          <Button type="button" variant="ghost" onPress={toggle}>
            {() => (backup() ? label().useApp : label().useBackup)}
          </Button>
        </Show>
      </form>
    );

export const MfaVerifyView = viewToken<MfaVerifyLogic>('idp-mfa-verify', mfaVerifyView);
