import { createMemo, createSignal, onMount, Show, type Component } from 'solid-js';
import { createStore } from 'solid-js/store';
import { fetchHa, saveHa, type HaPatch, type HaSensitivity, type HaSettings } from '../api/ha';
import { TabShell } from '../components/layout/TabShell';
import { PageHeader } from '../components/ui/PageHeader';
import { StaticConfigBlock } from '../components/ui/ConfigBlocks';
import { SelectInput, TextInput } from '../components/ui/FormField';
import { SavePanel } from '../components/ui/SavePanel';
import { Banner } from '../components/ui/Banner';
import { t } from '../i18n';
import { useDirtyTracker } from '../state/dirty';
import { pushToast } from '../state/toast';

type HaForm = {
  url: string;
  token: string;
  pipeline: string;
  sensitivity: HaSensitivity;
};

const BLANK: HaSettings = { url: '', token_set: false, pipeline: '', sensitivity: 'default' };

export const HaPage: Component = () => {
  const [base, setBase] = createSignal<HaSettings>(BLANK);
  const [form, setForm] = createStore<HaForm>({
    url: '',
    token: '',
    pipeline: '',
    sensitivity: 'default',
  });
  const [loading, setLoading] = createSignal(true);
  const [saving, setSaving] = createSignal(false);
  const [error, setError] = createSignal<string | null>(null);

  const applyBase = (settings: HaSettings) => {
    setBase(settings);
    setForm({
      url: settings.url,
      token: '',
      pipeline: settings.pipeline,
      sensitivity: settings.sensitivity,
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

  const dirty = createMemo(
    () =>
      form.url !== base().url ||
      form.token !== '' ||
      form.pipeline !== base().pipeline ||
      form.sensitivity !== base().sensitivity,
  );
  useDirtyTracker('ha', dirty);

  const discard = () => applyBase(base());

  const handleSave = async () => {
    if (saving() || loading()) return;
    const patch: HaPatch = {};
    if (form.url !== base().url) patch.url = form.url.trim();
    if (form.token !== '') patch.token = form.token.trim();
    if (form.pipeline !== base().pipeline) patch.pipeline = form.pipeline;
    if (form.sensitivity !== base().sensitivity) patch.sensitivity = form.sensitivity;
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

  const notConfigured = () => !loading() && base().url === '' && !base().token_set;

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
              label={t('haUrlLabel')}
              placeholder={t('haUrlPlaceholder') as string}
              hint={t('haUrlHint')}
              inputClass="overflow-x-auto text-ellipsis"
              value={form.url}
              disabled={loading()}
              onInput={(event) => setForm('url', event.currentTarget.value)}
            />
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
          </div>
        </StaticConfigBlock>
        <StaticConfigBlock title={t('haVoice') as string}>
          <div class="grid gap-3 pt-2">
            <SelectInput
              label={t('haPipelineLabel')}
              hint={t('haPipelineHint')}
              inputClass="truncate"
              value=""
              disabled
            >
              <option value="">{t('haPipelineDisabled')}</option>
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
      </div>
      <SavePanel
        dirty={dirty()}
        saving={saving()}
        onSave={() => handleSave().catch(() => undefined)}
        onDiscard={discard}
        note={t('haSaveNote') as string}
        saveLabel={t('haSaveBtn') as string}
      />
    </TabShell>
  );
};
