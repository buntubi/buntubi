import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { appearanceChanges, appearanceClient, AppearanceApiError, createAppearanceSync, type AppearanceChoices, type AppearanceState } from './appearance.js';

describe('appearanceChanges', () => {
  it('names the axes that differ, clears one that went, and leaves locked ones alone', () => {
    expect(appearanceChanges({ skin: 'soft', corner: 'round' }, { skin: 'glass' }, [])).toEqual({ skin: 'glass', corner: null });
    expect(appearanceChanges({ skin: 'soft' }, { skin: 'glass', corner: 'round' }, ['corner'])).toEqual({ skin: 'glass' });
    expect(appearanceChanges({ transparency: 0.5 }, { transparency: 0.5 }, [])).toEqual({});
    // The glass rim and light: a rim value cleared goes back as null, a locked one is left out.
    expect(appearanceChanges({ rim_width: 1.6, light: 'vertical' }, { rim_glow: 0.4, light: 'vertical', hover: 'on' }, ['hover'])).toEqual({ rim_width: null, rim_glow: 0.4 });
  });
});

describe('createAppearanceSync', () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  const state = (appearance: AppearanceChoices, locked: AppearanceState['locked'] = []): AppearanceState => ({ appearance, own: appearance, locked });

  it('applies what the account holds without saving it back, then saves one request for a burst of changes', async () => {
    // The account holds one axis; the page has its own default for the others, which is not saved.
    let page: AppearanceChoices = { skin: 'soft', corner: 'default' };
    const save = vi.fn(async (changes: Record<string, unknown>) => state({ ...page, ...changes } as AppearanceChoices));
    const sync = createAppearanceSync({ load: async () => state({ skin: 'glass' }), save, read: () => page, apply: (choices) => (page = choices) });
    expect(await sync.start()).toBe(true);
    sync.changed();
    await vi.advanceTimersByTimeAsync(1000);
    expect(save).not.toHaveBeenCalled();

    for (const opacity of [0.4, 0.45, 0.5]) {
      page = { ...page, transparency: opacity };
      sync.changed();
    }
    await vi.advanceTimersByTimeAsync(1000);
    expect(save).toHaveBeenCalledTimes(1);
    expect(save).toHaveBeenCalledWith({ transparency: 0.5 });
    sync.stop();
  });

  it('keeps going after a failed load or save', async () => {
    const errors: unknown[] = [];
    const page: AppearanceChoices = { skin: 'soft' };
    const failing = createAppearanceSync({ load: async () => Promise.reject(new Error('offline')), save: async () => state({}), read: () => page, apply: () => {}, onError: (e) => errors.push(e) });
    expect(await failing.start()).toBe(false);
    expect(errors).toHaveLength(1);

    let attempts = 0;
    let current: AppearanceChoices = { skin: 'soft' };
    const sync = createAppearanceSync({
      load: async () => state({ skin: 'soft' }),
      save: async () => {
        if (++attempts === 1) throw new Error('offline');
        return state({ skin: 'glass' });
      },
      read: () => current,
      apply: () => {},
      onError: (e) => errors.push(e),
    });
    await sync.start();
    current = { skin: 'glass' };
    sync.changed();
    await vi.advanceTimersByTimeAsync(1000);
    sync.changed();
    await vi.advanceTimersByTimeAsync(1000);
    expect(attempts).toBe(2);
  });

  it('resets by clearing every axis the deployment leaves open, then shows its defaults and locks', async () => {
    let page: AppearanceChoices = { skin: 'soft', corner: 'default', density: 'compact' };
    const save = vi.fn(async (_changes: Record<string, unknown>) => state({ skin: 'glass', corner: 'round' }, ['corner']));
    const sync = createAppearanceSync({ load: async () => state({ skin: 'paper', corner: 'round', density: 0.2 }, ['corner']), save, read: () => page, apply: (choices) => (page = { ...page, ...choices }) });
    await sync.start();

    // The page's own reset puts its defaults on, which are not saved as the person's choices.
    await sync.reset(() => {
      page = { skin: 'soft', corner: 'default' };
      sync.changed();
    });
    await vi.advanceTimersByTimeAsync(1000);
    expect(save).toHaveBeenCalledTimes(1);
    const cleared = save.mock.calls[0]![0];
    expect(cleared).not.toHaveProperty('corner');
    expect(Object.values(cleared).every((value) => value === null)).toBe(true);
    expect(cleared).toHaveProperty('density', null);
    expect(page).toMatchObject({ skin: 'glass', corner: 'round' });

    // A change after the reset is saved as usual.
    page = { ...page, density: 'comfortable' };
    sync.changed();
    await vi.advanceTimersByTimeAsync(1000);
    expect(save).toHaveBeenLastCalledWith({ density: 'comfortable' });
    sync.stop();
  });
});

describe('appearanceClient', () => {
  it('sends the person\'s token and says why a change was refused', async () => {
    const seen: { url: string; method?: string; auth?: string; body?: string }[] = [];
    const answer = (status: number, json: unknown) => async (url: URL | RequestInfo, init?: RequestInit) => {
      seen.push({ url: String(url), method: init?.method, auth: (init?.headers as Record<string, string>).authorization, body: init?.body as string | undefined });
      return new Response(JSON.stringify(json), { status });
    };
    const ok = appearanceClient({ issuer: 'https://id.example.test', accessToken: () => 'tok', fetch: answer(200, { appearance: { skin: 'glass' }, own: {}, locked: [] }) as typeof fetch });
    expect((await ok.update({ skin: 'glass' })).appearance).toEqual({ skin: 'glass' });
    expect(seen[0]).toEqual({ url: 'https://id.example.test/v1/appearance', method: 'PATCH', auth: 'Bearer tok', body: '{"skin":"glass"}' });
    const refused = appearanceClient({ issuer: 'https://id.example.test', accessToken: () => 'tok', fetch: answer(400, { error: 'corner_locked' }) as typeof fetch });
    await expect(refused.update({ corner: 'round' })).rejects.toMatchObject({ status: 400, code: 'corner_locked' });
    await expect(refused.get()).rejects.toBeInstanceOf(AppearanceApiError);
  });
});
