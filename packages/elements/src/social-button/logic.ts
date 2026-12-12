import type { ButtonSize } from '@fluixi-ui/button';

export const BUTTON_SIZES: readonly ButtonSize[] = ['sm', 'md', 'lg'];

/** `value` when it is a button size, else the default one. */
export const buttonSize = (value: string): ButtonSize => (BUTTON_SIZES as readonly string[]).includes(value) ? (value as ButtonSize) : 'md';

/** One provider's button: what any view of it draws from. */
export interface SocialButtonLogic {
  /** The provider's id: `google`, `github`. */
  provider: () => string;
  /** The text on the button, already worded for the page. */
  label: () => string;
  /** The provider's mark as SVG path data in a 24 by 24 box, or null for none. */
  icon: () => SocialIcon | null;
  /** Where the button leads: the provider's sign-in, a full page load. */
  href: () => string;
  go: () => void;
  /** The button's size, as fluixi-ui's Button takes it. */
  size: () => ButtonSize;
}

export interface SocialIcon {
  viewBox: string;
  paths: { d: string; fill?: string }[];
}
