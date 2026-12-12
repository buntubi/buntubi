/** The default look of idp-organization-select: the account list's rows, one per organization. */
import { initials } from '@utilsbi/text';
import { viewToken } from '@buntubi/sdk/view';
import { ChoiceList } from '../shared/choice-list.js';
import type { OrganizationSelectLogic } from './organization-select.js';

export const organizationSelectView = ({ busy, choose, label, organizations }: OrganizationSelectLogic) => (
  <ChoiceList
    label={label().list}
    busy={busy}
    onChoose={(id) => void choose(id)}
    choices={() =>
      organizations().map((organization) => ({
        id: organization.id,
        title: organization.name,
        state: label().roles[organization.role] ?? organization.role,
        initials: initials(organization.name),
      }))
    }
  />
);

export const OrganizationSelectView = viewToken<OrganizationSelectLogic>('idp-organization-select', organizationSelectView);
