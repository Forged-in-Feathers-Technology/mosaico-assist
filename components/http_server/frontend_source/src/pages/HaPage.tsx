import { createMemo, createSignal, For, onCleanup, onMount, Show, type Component } from 'solid-js';
import { createStore } from 'solid-js/store';
import {
  fetchHa,
  fetchHaTest,
  saveHa,
  startHaTest,
  type HaAgent,
  type HaBrain,
  type HaPatch,
  type HaPipeline,
  type HaSensitivity,
  type HaSlot,
  type HaSettings,
  type HaTestResult,
} from '../api/ha';
import { TabShell } from '../components/layout/TabShell';
import { PageHeader } from '../components/ui/PageHeader';
import { StaticConfigBlock } from '../components/ui/ConfigBlocks';
import { SelectInput, TextInput } from '../components/ui/FormField';
import { Button } from '../components/ui/Button';
import { SavePanel } from '../components/ui/SavePanel';
import { Banner } from '../components/ui/Banner';
import { Switch } from '../components/ui/Switch';
import { t } from '../i18n';
import type { Dict } from '../i18n/en';
import { useDirtyTracker } from '../state/dirty';
import { pushToast } from '../state/toast';

type HaForm = {
  url_local: string;
  url_remote: string;
  active: HaSlot;
  token: string;
  pipeline: string;
  sensitivity: HaSensitivity;
  brain: HaBrain;
  brain_agent: string;
  allow_locks: boolean;
  allow_alarm: boolean;
  allow_covers: boolean;
  allow_scripts: boolean;
};

const POLL_MS = 500;
const TEST_DEADLINE_MS = 12000;

/* Wire cause name (ma_ha_cause_name) to the copy key. Anything else uses haCauseUnknown. */
const CAUSE_KEYS: Record<string, string> = {
  url_invalid: 'haCauseUrlInvalid',
  no_token: 'haCauseNoToken',
  dns: 'haCauseDns',
  tcp: 'haCauseTcp',
  tls_untrusted: 'haCauseTlsUntrusted',
  tls_no_mem: 'haCauseTlsNoMem',
  tls_failed: 'haCauseTlsFailed',
  redirect: 'haCauseRedirect',
  not_ha: 'haCauseNotHa',
  auth_invalid: 'haCauseAuthInvalid',
  no_pipeline: 'haCauseNoPipeline',
  timeout: 'haCauseTimeout',
  busy: 'haCauseBusy',
};

/* The host shown in a failure comes from the URL field in this browser, never from the device. */
function hostOf(raw: string): string {
  const text = raw.trim();
  try {
    return new URL(text).host || text;
  } catch {
    return text;
  }
}

function fill(template: string, values: Record<string, string>): string {
  return template.replace(/\{(\w+)\}/g, (match, key: string) => values[key] ?? match);
}

/* The same origin the device compares (ma_ha_url_same): scheme and host in any case, default port,
 * trailing slash. A URL the browser cannot parse falls back to the trimmed text. An empty address
 * is not an origin. */
function sameOrigin(a: string, b: string): boolean {
  const x = a.trim();
  const y = b.trim();
  if (x === '' || y === '') return false;
  if (x === y) return true;
  try {
    return new URL(x).origin === new URL(y).origin;
  } catch {
    return false;
  }
}

type TestBanner = { kind: 'success' | 'warning' | 'error'; message: string };

const BLANK: HaSettings = {
  url_local: '',
  url_remote: '',
  active: 'local',
  token_set: false,
  pipeline: '',
  sensitivity: 'default',
  brain: 'auto',
  brain_agent: '',
  allow_locks: false,
  allow_alarm: false,
  allow_covers: false,
  allow_scripts: false,
  llm_key_set: false,
  llm_provider: '',
};

/* The brain select holds one string: a plain brain name, or ha:<agent id> for a listed agent. */
const HA_PREFIX = 'ha:';

export const HaPage: Component = () => {
  const [base, setBase] = createSignal<HaSettings>(BLANK);
  const [form, setForm] = createStore<HaForm>({
    url_local: '',
    url_remote: '',
    active: 'local',
    token: '',
    pipeline: '',
    sensitivity: 'default',
    brain: 'auto',
    brain_agent: '',
    allow_locks: false,
    allow_alarm: false,
    allow_covers: false,
    allow_scripts: false,
  });
  const [loading, setLoading] = createSignal(true);
  const [saving, setSaving] = createSignal(false);
  const [error, setError] = createSignal<string | null>(null);
  // Which address Test connection tests: the one last edited or selected.
  const [testTarget, setTestTarget] = createSignal<HaSlot>('local');

  const applyBase = (settings: HaSettings) => {
    setBase(settings);
    setTestTarget(settings.active);
    setForm({
      url_local: settings.url_local,
      url_remote: settings.url_remote,
      active: settings.active,
      token: '',
      pipeline: settings.pipeline,
      sensitivity: settings.sensitivity,
      brain: settings.brain,
      brain_agent: settings.brain_agent,
      allow_locks: settings.allow_locks,
      allow_alarm: settings.allow_alarm,
      allow_covers: settings.allow_covers,
      allow_scripts: settings.allow_scripts,
    });
  };

  const load = async () => {
    setError(null);
    setLoading(true);
    try {
      applyBase(await fetchHa());
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setLoading(false);
    }
  };

  onMount(() => {
    void load();
  });

  // The agent id only counts while Home Assistant is the chosen brain.
  const brainDirty = () =>
    form.brain !== base().brain || (form.brain === 'ha' && form.brain_agent !== base().brain_agent);
  // Only these fields make the device reconnect to Home Assistant (ma_ha_cfg connection_changed).
  const connectionDirty = () =>
    form.url_local !== base().url_local ||
    form.url_remote !== base().url_remote ||
    form.active !== base().active ||
    form.token !== '' ||
    form.pipeline !== base().pipeline ||
    form.sensitivity !== base().sensitivity;

  const dirty = createMemo(
    () =>
      form.url_local !== base().url_local ||
      form.url_remote !== base().url_remote ||
      form.active !== base().active ||
      form.token !== '' ||
      form.pipeline !== base().pipeline ||
      form.sensitivity !== base().sensitivity ||
      brainDirty() ||
      form.allow_locks !== base().allow_locks ||
      form.allow_alarm !== base().allow_alarm ||
      form.allow_covers !== base().allow_covers ||
      form.allow_scripts !== base().allow_scripts,
  );
  useDirtyTracker('ha', dirty);

  const discard = () => applyBase(base());

  /* CR-01: the device keeps the saved token only for the origins of the two saved addresses. A
   * save that sets an address of any other origin without a new token would clear it, so ask for
   * the token first. Switching which address is active never asks: no address changes. */
  const isNewOrigin = (address: string) =>
    address.trim() !== '' &&
    !sameOrigin(address, base().url_local) &&
    !sameOrigin(address, base().url_remote);
  const needsToken = () =>
    !loading() &&
    base().token_set &&
    form.token.trim() === '' &&
    ((form.url_local !== base().url_local && isNewOrigin(form.url_local)) ||
      (form.url_remote !== base().url_remote && isNewOrigin(form.url_remote)));

  const handleSave = async () => {
    if (saving() || loading()) return;
    if (needsToken()) {
      setError(t('haTokenNeededForUrl') as string);
      return;
    }
    const patch: HaPatch = {};
    if (form.url_local !== base().url_local) patch.url_local = form.url_local.trim();
    if (form.url_remote !== base().url_remote) patch.url_remote = form.url_remote.trim();
    if (form.active !== base().active) patch.active = form.active;
    if (form.token !== '') patch.token = form.token.trim();
    if (form.pipeline !== base().pipeline) patch.pipeline = form.pipeline;
    if (form.sensitivity !== base().sensitivity) patch.sensitivity = form.sensitivity;
    if (brainDirty()) {
      patch.brain = form.brain;
      if (form.brain === 'ha') patch.brain_agent = form.brain_agent;
    }
    if (form.allow_locks !== base().allow_locks) patch.allow_locks = form.allow_locks;
    if (form.allow_alarm !== base().allow_alarm) patch.allow_alarm = form.allow_alarm;
    if (form.allow_covers !== base().allow_covers) patch.allow_covers = form.allow_covers;
    if (form.allow_scripts !== base().allow_scripts) patch.allow_scripts = form.allow_scripts;
    if (Object.keys(patch).length === 0) return;
    setSaving(true);
    setError(null);
    try {
      await saveHa(patch);
      applyBase(await fetchHa());
      pushToast(t('haSavedToast') as string, 'success');
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSaving(false);
    }
  };

  /* Test connection (CFG-02) and the pipeline picker (CFG-03, D-15). */
  const [testing, setTesting] = createSignal(false);
  const [banner, setBanner] = createSignal<TestBanner | null>(null);
  const [adminWarn, setAdminWarn] = createSignal(false);
  const [pipelines, setPipelines] = createSignal<HaPipeline[] | null>(null);
  // Conversation agents of the last successful test; null until one lists them.
  const [agents, setAgents] = createSignal<HaAgent[] | null>(null);
  let pollTimer: number | undefined;
  let testRun = 0;

  onCleanup(() => {
    testRun += 1;
    if (pollTimer !== undefined) window.clearTimeout(pollTimer);
  });

  const testUrl = () => (testTarget() === 'remote' ? form.url_remote : form.url_local);

  const causeMessage = (cause: string, status: number): string => {
    const key = CAUSE_KEYS[cause] ?? 'haCauseUnknown';
    return fill(t(key as keyof Dict) as string, {
      host: hostOf(testUrl()),
      status: String(status),
    });
  };

  const finishTest = (result: HaTestResult | null, cause: string) => {
    setTesting(false);
    if (result && result.ok && cause === 'ok') {
      const n = result.pipelines.length;
      const key = n === 1 ? 'haTestOkOne' : 'haTestOkMany';
      setBanner({
        kind: 'success',
        message: fill(t(key as keyof Dict) as string, {
          version: result.ha_version,
          n: String(n),
        }),
      });
      setAdminWarn(result.admin);
      setPipelines(result.pipelines);
      setAgents(result.agents_ok ? result.agents : null);
      // Keep the stored pipeline selected when it is still listed, else fall back to preferred.
      if (form.pipeline !== '' && !result.pipelines.some((p) => p.id === form.pipeline)) {
        setForm('pipeline', '');
      }
      return;
    }
    setPipelines(null);
    setAgents(null);
    setAdminWarn(result?.admin === true && cause === 'no_pipeline');
    setBanner({
      kind: cause === 'no_pipeline' ? 'warning' : 'error',
      message: causeMessage(cause, result?.http_status ?? 0),
    });
  };

  const handleTest = async () => {
    if (testing()) return;
    const run = ++testRun;
    setTesting(true);
    setBanner(null);
    setAdminWarn(false);
    setPipelines(null);
    setAgents(null);
    try {
      const started = await startHaTest({ url: testUrl().trim(), token: form.token.trim() });
      if (run !== testRun) return;
      if (started === 'busy') {
        finishTest(null, 'busy');
        return;
      }
    } catch (err) {
      if (run !== testRun) return;
      // The device answers 400 with {"error":"url_invalid"} or {"error":"no_token"}.
      const name = (err as Error).message;
      finishTest(null, name in CAUSE_KEYS ? name : 'unknown');
      return;
    }
    const deadline = Date.now() + TEST_DEADLINE_MS;
    const poll = async () => {
      if (run !== testRun) return;
      let result: HaTestResult | null = null;
      try {
        result = await fetchHaTest();
      } catch {
        result = null; // transient: keep polling until the deadline
      }
      if (run !== testRun) return;
      if (result && result.state === 'done') {
        finishTest(result, result.ok ? 'ok' : result.cause);
        return;
      }
      if (Date.now() >= deadline) {
        finishTest(null, 'timeout');
        return;
      }
      pollTimer = window.setTimeout(() => void poll(), POLL_MS);
    };
    pollTimer = window.setTimeout(() => void poll(), POLL_MS);
  };

  const pipelineChoices = () => pipelines() ?? [];
  const pipelineReady = () => !testing() && pipelines() !== null;
  // The select only re-applies `value` when it changes; reading the list here re-applies it
  // after the options are rendered.
  const pipelineValue = () => (pipelines() === null ? '' : form.pipeline);

  const listedAgents = () => agents() ?? [];
  // Agent ids the select must still show although the last test did not list them: the saved
  // one and the one picked now, each as "{name} (not listed)".
  const unlistedAgentIds = () => {
    const ids: string[] = [];
    const add = (brain: HaBrain, id: string) => {
      if (brain === 'ha' && !ids.includes(id) && !listedAgents().some((a) => a.id === id)) {
        ids.push(id);
      }
    };
    add(base().brain, base().brain_agent);
    add(form.brain, form.brain_agent);
    return ids;
  };
  const unlistedLabel = (id: string) =>
    fill(t('haBrainNotListed') as string, { name: id === '' ? (t('haBrainHaGroup') as string) : id });
  const brainValue = () => {
    void agents(); // re-apply the value after the options are rendered
    return form.brain === 'ha' ? HA_PREFIX + form.brain_agent : form.brain;
  };
  const brainTitle = () => {
    if (form.brain !== 'ha') return undefined;
    return listedAgents().find((a) => a.id === form.brain_agent)?.name ?? form.brain_agent;
  };
  const brainChoiceHint = () => {
    switch (form.brain) {
      case 'claw':
        return t('haBrainClawHint') as string;
      case 'ha':
        return t('haBrainHaHint') as string;
      case 'off':
        return t('haBrainOffHint') as string;
      default:
        return t('haBrainAutoHint') as string;
    }
  };
  const brainListHint = () => {
    const list = agents();
    if (list === null) return t('haBrainListHint') as string;
    return list.length === 0 ? (t('haBrainNoAi') as string) : '';
  };
  // The warning follows the switches as shown, saved or not.
  const anySafetyOn = () =>
    form.allow_locks || form.allow_alarm || form.allow_covers || form.allow_scripts;
  const noKeyWarn = () => !loading() && form.brain === 'claw' && !base().llm_key_set;
  const trialWarn = () => !loading() && base().llm_provider === 'trial';

  const handleBrain = (value: string) => {
    if (value.startsWith(HA_PREFIX)) {
      setForm('brain', 'ha');
      setForm('brain_agent', value.slice(HA_PREFIX.length));
      return;
    }
    setForm('brain', value === 'claw' || value === 'off' ? value : 'auto');
  };

  const notConfigured = () =>
    !loading() && base().url_local === '' && base().url_remote === '' && !base().token_set;
  const activeEmpty = () =>
    !loading() && (form.active === 'remote' ? form.url_remote : form.url_local).trim() === '';
  const testWhich = () =>
    (testTarget() === 'remote' ? t('haTestWhichRemote') : t('haTestWhichLocal')) as string;

  return (
    <TabShell>
      <PageHeader title={t('navHa') as string} description={t('haDesc') as string} />
      <Show when={error()}>
        <div class="px-5 pt-4">
          <Banner kind="error" message={error() ?? undefined} />
        </div>
      </Show>
      <Show when={notConfigured()}>
        <div class="px-5 pt-4">
          <div class="flex flex-col gap-1">
            <h3 class="m-0 text-[0.9rem] font-semibold text-[var(--color-text-primary)]">
              {t('haEmptyTitle')}
            </h3>
            <p class="m-0 text-[0.85rem] text-[var(--color-text-muted)]">{t('haEmptyBody')}</p>
          </div>
        </div>
      </Show>
      <div class="divide-y divide-[var(--color-border-subtle)] mt-2">
        <StaticConfigBlock title={t('haConnection') as string}>
          <div class="grid gap-3 pt-2">
            <TextInput
              type="url"
              label={t('haLocalLabel')}
              placeholder={t('haLocalPlaceholder') as string}
              hint={t('haLocalHint')}
              inputClass="overflow-x-auto text-ellipsis"
              value={form.url_local}
              disabled={loading()}
              onFocus={() => setTestTarget('local')}
              onInput={(event) => {
                setTestTarget('local');
                setForm('url_local', event.currentTarget.value);
              }}
            />
            <TextInput
              type="url"
              label={t('haRemoteLabel')}
              placeholder={t('haRemotePlaceholder') as string}
              hint={t('haRemoteHint')}
              inputClass="overflow-x-auto text-ellipsis"
              value={form.url_remote}
              disabled={loading()}
              onFocus={() => setTestTarget('remote')}
              onInput={(event) => {
                setTestTarget('remote');
                setForm('url_remote', event.currentTarget.value);
              }}
            />
            <SelectInput
              label={t('haActiveLabel')}
              hint={t('haActiveHint')}
              value={form.active}
              disabled={loading()}
              onChange={(event) => {
                const next: HaSlot = event.currentTarget.value === 'remote' ? 'remote' : 'local';
                setForm('active', next);
                setTestTarget(next);
              }}
            >
              <option value="local">{t('haActiveLocal')}</option>
              <option value="remote">{t('haActiveRemote')}</option>
            </SelectInput>
            <Show when={activeEmpty()}>
              <Banner kind="warning" message={t('haActiveEmpty') as string} />
            </Show>
            <TextInput
              type="password"
              label={t('haTokenLabel')}
              placeholder={
                (base().token_set ? t('haTokenPlaceholderSet') : t('haTokenPlaceholderNew')) as string
              }
              hint={
                <>
                  <span
                    class={
                      base().token_set
                        ? 'font-medium text-[var(--color-green)]'
                        : 'font-medium text-[var(--color-text-muted)]'
                    }
                  >
                    {base().token_set ? t('haTokenSaved') : t('haNoToken')}
                  </span>
                  {' · '}
                  {t('haTokenHint')}
                </>
              }
              value={form.token}
              disabled={loading()}
              onInput={(event) => setForm('token', event.currentTarget.value)}
            />
            <Show when={needsToken()}>
              <Banner kind="warning" message={t('haTokenNeededForUrl') as string} />
            </Show>
            <div class="flex flex-col gap-2">
              <div class="flex flex-wrap items-center gap-3">
                <Button
                  variant="secondary"
                  disabled={testing() || loading()}
                  onClick={() => void handleTest()}
                >
                  {testing() ? t('haTesting') : t('haTestBtn')}
                </Button>
                <small class="text-[0.72rem] leading-snug text-[var(--color-text-secondary)]/85">
                  {fill(t('haTestHint') as string, { which: testWhich() })}
                </small>
              </div>
              <Show when={testing()}>
                <Banner kind="info" message={t('haTestContacting') as string} />
              </Show>
              <Show when={banner()}>
                {(b) => <Banner kind={b().kind} message={b().message} />}
              </Show>
              <Show when={adminWarn()}>
                <Banner kind="warning" message={t('haAdminWarning') as string} />
              </Show>
            </div>
          </div>
        </StaticConfigBlock>
        <StaticConfigBlock title={t('haVoice') as string}>
          <div class="grid gap-3 pt-2">
            <SelectInput
              label={t('haPipelineLabel')}
              hint={t('haPipelineHint')}
              inputClass="truncate"
              value={pipelineValue()}
              disabled={!pipelineReady()}
              title={
                form.pipeline
                  ? pipelineChoices().find((p) => p.id === form.pipeline)?.name
                  : undefined
              }
              onChange={(event) => setForm('pipeline', event.currentTarget.value)}
            >
              <Show
                when={pipelineReady()}
                fallback={
                  <option value="">
                    {testing() ? t('haPipelineLoading') : t('haPipelineDisabled')}
                  </option>
                }
              >
                <option value="">{t('haPipelinePreferred')}</option>
                <For each={pipelineChoices()}>
                  {(p) => (
                    <option value={p.id} title={p.name}>
                      {p.name}
                    </option>
                  )}
                </For>
              </Show>
            </SelectInput>
            <SelectInput
              label={t('haSensitivityLabel')}
              hint={t('haSensitivityHint')}
              value={form.sensitivity}
              disabled={loading()}
              onChange={(event) =>
                setForm('sensitivity', event.currentTarget.value === 'quick' ? 'quick' : 'default')
              }
            >
              <option value="default">{t('haSensitivityDefault')}</option>
              <option value="quick">{t('haSensitivityQuick')}</option>
            </SelectInput>
          </div>
        </StaticConfigBlock>
        <StaticConfigBlock title={t('haBrainBlock') as string}>
          <div class="grid gap-3 pt-2">
            <p class="m-0 text-[0.8rem] text-[var(--color-text-secondary)]">{t('haBrainHint')}</p>
            <SelectInput
              label={t('haBrainLabel')}
              hint={brainChoiceHint()}
              inputClass="truncate"
              value={brainValue()}
              disabled={loading()}
              title={brainTitle()}
              onChange={(event) => handleBrain(event.currentTarget.value)}
            >
              <option value="auto">{t('haBrainAuto')}</option>
              <option value="claw">{t('haBrainClaw')}</option>
              <Show when={listedAgents().length > 0 || unlistedAgentIds().length > 0}>
                <optgroup label={t('haBrainHaGroup') as string}>
                  <For each={listedAgents()}>
                    {(a) => (
                      <option value={HA_PREFIX + a.id} title={a.name}>
                        {a.name}
                      </option>
                    )}
                  </For>
                  <For each={unlistedAgentIds()}>
                    {(id) => (
                      <option value={HA_PREFIX + id} title={id}>
                        {unlistedLabel(id)}
                      </option>
                    )}
                  </For>
                </optgroup>
              </Show>
              <option value="off">{t('haBrainOff')}</option>
            </SelectInput>
            <Show when={brainListHint()}>
              <small class="text-[0.72rem] leading-snug text-[var(--color-text-secondary)]/85">
                {brainListHint()}
              </small>
            </Show>
            <Show when={noKeyWarn()}>
              <Banner kind="warning" message={t('haBrainNoKey') as string} />
            </Show>
            <Show when={trialWarn()}>
              <Banner kind="warning" message={t('haBrainTrial') as string} />
            </Show>
          </div>
        </StaticConfigBlock>
        <StaticConfigBlock title={t('haSafetyBlock') as string}>
          <div class="grid gap-3 pt-2">
            <Banner kind="info" message={t('haSafetyNote') as string} />
            <Switch
              checked={form.allow_locks}
              disabled={loading()}
              label={t('haSafetyLocks') as string}
              hint={t('haSafetyLocksHint') as string}
              onChange={(v) => setForm('allow_locks', v)}
            />
            <Switch
              checked={form.allow_alarm}
              disabled={loading()}
              label={t('haSafetyAlarm') as string}
              hint={t('haSafetyAlarmHint') as string}
              onChange={(v) => setForm('allow_alarm', v)}
            />
            <Switch
              checked={form.allow_covers}
              disabled={loading()}
              label={t('haSafetyCovers') as string}
              hint={t('haSafetyCoversHint') as string}
              onChange={(v) => setForm('allow_covers', v)}
            />
            <Switch
              checked={form.allow_scripts}
              disabled={loading()}
              label={t('haSafetyScripts') as string}
              hint={t('haSafetyScriptsHint') as string}
              onChange={(v) => setForm('allow_scripts', v)}
            />
            <Show when={anySafetyOn()}>
              <Banner kind="warning" message={t('haSafetyOnWarn') as string} />
            </Show>
          </div>
        </StaticConfigBlock>
      </div>
      <SavePanel
        dirty={dirty()}
        saving={saving()}
        onSave={() => handleSave().catch(() => undefined)}
        onDiscard={discard}
        note={connectionDirty() ? (t('haSaveNote') as string) : undefined}
        saveLabel={t('haSaveBtn') as string}
      />
    </TabShell>
  );
};
