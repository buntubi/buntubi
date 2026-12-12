/** The default look of idp-account-select: the signed-in accounts, then another one. */
import { initials } from '@utilsbi/text';
import { viewToken } from '@buntubi/sdk/view';
import { ChoiceList } from '../shared/choice-list.js';
import type { AccountSelectLogic } from './account-select.js';

export const accountSelectView = ({ busy, choose, label, accounts, other }: AccountSelectLogic) => (
  <ChoiceList
    label={label().list}
    busy={busy}
    onChoose={(id) => void choose(id)}
    choices={() =>
      accounts().map((account) => ({
        id: account.id,
        title: account.name || account.email,
        detail: account.name ? account.email : undefined,
        state: label().signedIn,
        picture: account.picture,
        initials: initials(account.name || account.email),
      }))
    }
    extra={{ id: '+other', title: () => label().other, onChoose: other }}
  />
);

export const AccountSelectView = viewToken<AccountSelectLogic>('idp-account-select', accountSelectView);
