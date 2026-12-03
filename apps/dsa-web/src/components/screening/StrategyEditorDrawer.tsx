// Strategy editor drawer: structured form + advanced YAML tab for custom screening strategies.

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Drawer, Select, Button, ConfirmDialog, InlineAlert, Checkbox } from '../common';
import { screeningApi, type ScreeningStrategy, type ScreeningStrategyValidation } from '../../api/screening';
import { SCREENING_TEXT } from '../../locales/screening';
import type { UiLanguage } from '../../i18n/uiText';

const CATEGORY_OPTIONS = ['framework', 'income', 'momentum', 'quality', 'reversal', 'trend', 'value'];
const MARKET_OPTIONS = ['cn', 'us'];
const FACTOR_KEYS = ['value', 'stability', 'liquidity', 'momentum', 'activity', 'reversal', 'size'];

interface FilterField {
  key: string;
  yamlKey: string;
  labelKey: 'filterPeMin' | 'filterPeMax' | 'filterPbMin' | 'filterPbMax' | 'filterPriceMin' | 'filterPriceMax' | 'filterAmountMin' | 'filterMarketCapMin' | 'filterChangeMin' | 'filterChangeMax' | 'filterVolumeRatioMin' | 'filterTurnoverMin';
  step: string;
}

const FILTER_FIELDS: FilterField[] = [
  { key: 'peMin', yamlKey: 'pe_ttm_min', labelKey: 'filterPeMin', step: '0.1' },
  { key: 'peMax', yamlKey: 'pe_ttm_max', labelKey: 'filterPeMax', step: '0.1' },
  { key: 'pbMin', yamlKey: 'pb_min', labelKey: 'filterPbMin', step: '0.1' },
  { key: 'pbMax', yamlKey: 'pb_max', labelKey: 'filterPbMax', step: '0.1' },
  { key: 'priceMin', yamlKey: 'price_min', labelKey: 'filterPriceMin', step: '0.1' },
  { key: 'priceMax', yamlKey: 'price_max', labelKey: 'filterPriceMax', step: '0.1' },
  { key: 'amountMin', yamlKey: 'amount_min', labelKey: 'filterAmountMin', step: '1000000' },
  { key: 'marketCapMin', yamlKey: 'market_cap_min', labelKey: 'filterMarketCapMin', step: '100000000' },
  { key: 'changeMin', yamlKey: 'change_pct_min', labelKey: 'filterChangeMin', step: '0.1' },
  { key: 'changeMax', yamlKey: 'change_pct_max', labelKey: 'filterChangeMax', step: '0.1' },
  { key: 'volumeRatioMin', yamlKey: 'volume_ratio_min', labelKey: 'filterVolumeRatioMin', step: '0.1' },
  { key: 'turnoverMin', yamlKey: 'turnover_rate_min', labelKey: 'filterTurnoverMin', step: '0.1' },
];

interface BooleanField {
  key: string;
  yamlKey: string;
  labelKey: 'filterMacdCross' | 'filterDifAboveZero' | 'filterHistAboveMa5' | 'filterPriceNewLow' | 'filterDifNotNewLow' | 'filterDifBelowZero' | 'filterHistBelowMa5';
}

const BULLISH_BOOLEAN_FIELDS: BooleanField[] = [
  { key: 'macdCross', yamlKey: 'require_macd_golden_cross', labelKey: 'filterMacdCross' },
  { key: 'difAboveZero', yamlKey: 'require_dif_above_zero', labelKey: 'filterDifAboveZero' },
  { key: 'histAboveMa5', yamlKey: 'require_macd_hist_above_ma5', labelKey: 'filterHistAboveMa5' },
];

const DIVERGENCE_BOOLEAN_FIELDS: BooleanField[] = [
  { key: 'priceNewLow', yamlKey: 'require_price_new_low', labelKey: 'filterPriceNewLow' },
  { key: 'difNotNewLow', yamlKey: 'require_dif_not_new_low', labelKey: 'filterDifNotNewLow' },
  { key: 'difBelowZero', yamlKey: 'require_dif_below_zero', labelKey: 'filterDifBelowZero' },
  { key: 'histBelowMa5', yamlKey: 'require_macd_hist_below_ma5', labelKey: 'filterHistBelowMa5' },
];

const BOOLEAN_FIELDS: BooleanField[] = [...BULLISH_BOOLEAN_FIELDS, ...DIVERGENCE_BOOLEAN_FIELDS];

const DEFAULT_WEIGHTS: Record<string, string> = {
  value: '0.25',
  stability: '0.15',
  liquidity: '0.15',
  momentum: '0.15',
  activity: '0.15',
  reversal: '0.10',
  size: '0.05',
};

interface StrategyEditorDrawerProps {
  isOpen: boolean;
  onClose: () => void;
  language: UiLanguage;
  editing: ScreeningStrategy | null;
  onSaved: (name: string) => void;
  onDeleted: (name: string) => void;
}

const quote = (value: string): string => `"${value.replace(/\\/g, '\\\\').replace(/"/g, '\\"')}"`;

interface ParsedStrategyForm {
  displayName: string;
  description: string;
  category: string;
  market: string;
  maxOutput: string;
  filters: Record<string, string>;
  booleans: Record<string, boolean>;
  weights: Record<string, string>;
}

function unquoteScalar(raw: string): string {
  let value = raw.trim();
  if ((value.startsWith('"') && value.endsWith('"')) || (value.startsWith("'") && value.endsWith("'"))) {
    value = value.slice(1, -1).replace(/\\"/g, '"').replace(/\\'/g, "'");
  }
  return value;
}

/**
 * Lightweight parser for the fixed strategy schema: pulls the flat scalar fields,
 * hard_filter numbers/booleans and factor weights back into form state. It does not
 * parse multi-line block scalars (e.g. ranking_hints), which stay owned by the YAML tab.
 */
export function parseStrategyForm(yaml: string): ParsedStrategyForm {
  const result: ParsedStrategyForm = {
    displayName: '',
    description: '',
    category: 'value',
    market: 'cn',
    maxOutput: '5',
    filters: {},
    booleans: {},
    weights: { ...DEFAULT_WEIGHTS },
  };
  const filterByYamlKey = new Map(FILTER_FIELDS.map((field) => [field.yamlKey, field.key]));
  const boolByYamlKey = new Map(BOOLEAN_FIELDS.map((field) => [field.yamlKey, field.key]));
  let section: 'top' | 'hard_filters' | 'factor_weights' | 'other' = 'top';

  for (const line of yaml.split(/\r?\n/)) {
    if (!line.trim() || line.trim().startsWith('#')) continue;
    const match = /^(\s*)([A-Za-z0-9_]+):\s*(.*)$/.exec(line);
    if (!match) continue;
    const indent = match[1].length;
    const key = match[2];
    const raw = match[3];

    if (indent === 0) {
      section = key === 'screening' ? 'other' : 'top';
      if (key === 'display_name') result.displayName = unquoteScalar(raw);
      else if (key === 'description') result.description = unquoteScalar(raw);
      else if (key === 'category') result.category = unquoteScalar(raw) || 'value';
      continue;
    }

    if (indent === 2) {
      if (key === 'hard_filters') section = 'hard_filters';
      else if (key === 'factor_weights') section = 'factor_weights';
      else section = 'other';
      if (key === 'market_scope') {
        const arrayMatch = /\[([^\]]*)\]/.exec(raw);
        const first = arrayMatch?.[1]?.split(',')[0]?.trim();
        if (first) result.market = unquoteScalar(first);
      } else if (key === 'max_output' && raw.trim()) {
        result.maxOutput = unquoteScalar(raw);
      }
      continue;
    }

    if (section === 'hard_filters') {
      const filterKey = filterByYamlKey.get(key);
      if (filterKey) result.filters[filterKey] = unquoteScalar(raw);
      const boolKey = boolByYamlKey.get(key);
      if (boolKey) result.booleans[boolKey] = /^true$/i.test(unquoteScalar(raw));
    } else if (section === 'factor_weights' && FACTOR_KEYS.includes(key)) {
      result.weights[key] = unquoteScalar(raw);
    }
  }
  return result;
}

function extractErrorMessage(error: unknown, fallback: string): string {
  if (error && typeof error === 'object' && 'response' in error) {
    const data = (error as { response?: { data?: { detail?: { message?: string } } } }).response?.data;
    const message = data?.detail?.message;
    if (message) return message;
  }
  if (error instanceof Error && error.message) return error.message;
  return fallback;
}

export const StrategyEditorDrawer: React.FC<StrategyEditorDrawerProps> = ({
  isOpen,
  onClose,
  language,
  editing,
  onSaved,
  onDeleted,
}) => {
  const copy = SCREENING_TEXT[language];
  const isEdit = Boolean(editing);

  const [mode, setMode] = useState<'form' | 'yaml'>('form');
  const [id, setId] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [description, setDescription] = useState('');
  const [category, setCategory] = useState('value');
  const [market, setMarket] = useState('cn');
  const [maxOutput, setMaxOutput] = useState('5');
  const [filters, setFilters] = useState<Record<string, string>>({});
  const [booleans, setBooleans] = useState<Record<string, boolean>>({});
  const [weights, setWeights] = useState<Record<string, string>>({ ...DEFAULT_WEIGHTS });
  const [yamlText, setYamlText] = useState('');
  const [issues, setIssues] = useState<ScreeningStrategyValidation['issues']>([]);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const validateTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const resetForm = useCallback(() => {
    if (editing?.yaml) {
      const parsed = parseStrategyForm(editing.yaml);
      setYamlText(editing.yaml);
      setMode('yaml');
      setId(editing.id);
      setDisplayName(parsed.displayName);
      setDescription(parsed.description);
      setCategory(parsed.category);
      setMarket(parsed.market);
      setMaxOutput(parsed.maxOutput);
      setFilters(parsed.filters);
      setBooleans(parsed.booleans);
      setWeights(parsed.weights);
    } else {
      setYamlText('');
      setMode('form');
      setId('');
      setDisplayName('');
      setDescription('');
      setCategory('value');
      setMarket('cn');
      setMaxOutput('5');
      setFilters({});
      setBooleans({});
      setWeights({ ...DEFAULT_WEIGHTS });
    }
    setIssues([]);
    setError(null);
    setConfirmDelete(false);
  }, [editing]);

  useEffect(() => {
    if (isOpen) resetForm();
  }, [isOpen, resetForm]);

  const buildYaml = useCallback((): string => {
    const filterLines = FILTER_FIELDS
      .filter((field) => (filters[field.key] ?? '').trim() !== '')
      .map((field) => `    ${field.yamlKey}: ${Number(filters[field.key])}`);
    const booleanLines = BOOLEAN_FIELDS
      .filter((field) => Boolean(booleans[field.key]))
      .map((field) => `    ${field.yamlKey}: true`);
    const weightLines = FACTOR_KEYS
      .filter((key) => (weights[key] ?? '').trim() !== '')
      .map((key) => `    ${key}: ${Number(weights[key])}`);

    const lines: string[] = [
      `name: ${id.trim() || 'unnamed_strategy'}`,
      `display_name: ${quote(displayName.trim() || id.trim() || '未命名策略')}`,
      `description: ${quote(description.trim())}`,
      'version: "1"',
      `category: ${category}`,
      `tags: [${category}]`,
      'screening:',
      '  enabled: true',
      `  market_scope: [${market}]`,
      '  hard_filters:',
      '    exclude_st: true',
      ...filterLines,
      ...booleanLines,
    ];
    if (weightLines.length > 0) {
      lines.push('  factor_weights:');
      lines.push(...weightLines);
    }
    lines.push(`  max_output: ${Number(maxOutput) || 5}`);
    return `${lines.join('\n')}\n`;
  }, [id, displayName, description, category, market, maxOutput, filters, booleans, weights]);

  const runValidation = useCallback(async (yaml: string) => {
    if (!yaml.trim()) return;
    try {
      const result = await screeningApi.validateStrategy(yaml);
      setIssues(result.issues || []);
    } catch {
      // Validation is advisory while editing; save still re-validates server-side.
    }
  }, []);

  useEffect(() => {
    if (!isOpen || mode !== 'yaml') return undefined;
    if (validateTimer.current) clearTimeout(validateTimer.current);
    validateTimer.current = setTimeout(() => void runValidation(yamlText), 400);
    return () => {
      if (validateTimer.current) clearTimeout(validateTimer.current);
    };
  }, [isOpen, mode, yamlText, runValidation]);

  const handleSave = useCallback(async () => {
    setError(null);
    const yaml = mode === 'yaml' ? yamlText : buildYaml();
    if (!yaml.trim()) {
      setError(copy.strategyHint);
      return;
    }
    setSaving(true);
    try {
      if (isEdit && editing) {
        await screeningApi.updateStrategy(editing.id, yaml);
        onSaved(editing.id);
      } else {
        const created = await screeningApi.createStrategy(yaml);
        onSaved(created.name);
      }
      onClose();
    } catch (err) {
      setError(extractErrorMessage(err, copy.submitFailed));
    } finally {
      setSaving(false);
    }
  }, [mode, yamlText, buildYaml, isEdit, editing, copy, onSaved, onClose]);

  const handleDelete = useCallback(async () => {
    if (!editing) return;
    setError(null);
    setSaving(true);
    try {
      await screeningApi.deleteStrategy(editing.id);
      onDeleted(editing.id);
      onClose();
    } catch (err) {
      setError(extractErrorMessage(err, copy.submitFailed));
      setSaving(false);
    }
  }, [editing, copy.submitFailed, onDeleted, onClose]);

  const categoryLabel = (value: string) => SCREENING_TEXT[language][value as keyof typeof SCREENING_TEXT.zh] || value;

  const issueErrors = useMemo(() => issues.filter((issue) => issue.severity === 'error'), [issues]);
  const issueWarnings = useMemo(() => issues.filter((issue) => issue.severity !== 'error'), [issues]);

  return (
    <>
      <Drawer isOpen={isOpen} onClose={onClose} title={isEdit ? copy.strategyEditorTitleEdit : copy.strategyEditorTitleNew} width="max-w-3xl">
        <div className="space-y-5">
          <div className="flex gap-2">
            <Button variant={mode === 'form' ? 'primary' : 'secondary'} size="sm" onClick={() => { setMode('form'); setYamlText(buildYaml()); }}>
              {copy.tabForm}
            </Button>
            <Button variant={mode === 'yaml' ? 'primary' : 'secondary'} size="sm" onClick={() => { setYamlText(mode === 'form' ? buildYaml() : yamlText); setMode('yaml'); }}>
              {copy.tabYaml}
            </Button>
          </div>

          {mode === 'form' ? (
            <div className="grid gap-4 sm:grid-cols-2">
              <label className="space-y-2 text-xs font-medium text-secondary-text">
                {copy.fieldId}
                <input
                  className="h-11 w-full rounded-xl border border-border bg-surface px-3 text-sm text-foreground outline-none focus:border-cyan disabled:opacity-50"
                  value={id}
                  disabled={isEdit}
                  placeholder="e.g. low_pe_quality"
                  onChange={(event) => setId(event.target.value)}
                />
              </label>
              <label className="space-y-2 text-xs font-medium text-secondary-text">
                {copy.fieldDisplayName}
                <input
                  className="h-11 w-full rounded-xl border border-border bg-surface px-3 text-sm text-foreground outline-none focus:border-cyan"
                  value={displayName}
                  onChange={(event) => setDisplayName(event.target.value)}
                />
              </label>
              <label className="space-y-2 text-xs font-medium text-secondary-text sm:col-span-2">
                {copy.fieldDescription}
                <textarea
                  className="min-h-16 w-full rounded-xl border border-border bg-surface px-3 py-2 text-sm text-foreground outline-none focus:border-cyan"
                  value={description}
                  onChange={(event) => setDescription(event.target.value)}
                />
              </label>
              <Select
                label={copy.fieldCategory}
                value={category}
                onChange={setCategory}
                options={CATEGORY_OPTIONS.map((value) => ({ value, label: categoryLabel(value) }))}
              />
              <Select
                label={copy.fieldMarket}
                value={market}
                onChange={setMarket}
                options={MARKET_OPTIONS.map((value) => ({ value, label: value.toUpperCase() }))}
              />
              <label className="space-y-2 text-xs font-medium text-secondary-text">
                {copy.fieldMaxOutput}
                <input
                  type="number"
                  min={1}
                  max={100}
                  className="h-11 w-full rounded-xl border border-border bg-surface px-3 text-sm text-foreground outline-none focus:border-cyan"
                  value={maxOutput}
                  onChange={(event) => setMaxOutput(event.target.value)}
                />
              </label>

              <div className="sm:col-span-2">
                <div className="mb-2 text-xs font-medium text-secondary-text">{copy.fieldFilters}</div>
                <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
                  {FILTER_FIELDS.map((field) => (
                    <label key={field.key} className="space-y-1.5 text-xs text-secondary-text">
                      {copy[field.labelKey]}
                      <input
                        type="number"
                        step={field.step}
                        className="h-10 w-full rounded-lg border border-border bg-surface px-3 text-sm text-foreground outline-none focus:border-cyan"
                        value={filters[field.key] ?? ''}
                        onChange={(event) => setFilters((prev) => ({ ...prev, [field.key]: event.target.value }))}
                      />
                    </label>
                  ))}
                </div>
              </div>

              <div className="sm:col-span-2">
                <div className="mb-2 text-xs font-medium text-secondary-text">{copy.fieldMacdSignals}</div>
                <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
                  {BULLISH_BOOLEAN_FIELDS.map((field) => (
                    <Checkbox
                      key={field.key}
                      label={copy[field.labelKey]}
                      checked={Boolean(booleans[field.key])}
                      onChange={(event) => setBooleans((prev) => ({ ...prev, [field.key]: event.target.checked }))}
                    />
                  ))}
                </div>
              </div>

              <div className="sm:col-span-2">
                <div className="mb-2 text-xs font-medium text-secondary-text">{copy.fieldDivergenceSignals}</div>
                <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
                  {DIVERGENCE_BOOLEAN_FIELDS.map((field) => (
                    <Checkbox
                      key={field.key}
                      label={copy[field.labelKey]}
                      checked={Boolean(booleans[field.key])}
                      onChange={(event) => setBooleans((prev) => ({ ...prev, [field.key]: event.target.checked }))}
                    />
                  ))}
                </div>
              </div>

              <div className="sm:col-span-2">
                <div className="mb-2 text-xs font-medium text-secondary-text">{copy.fieldFactorWeights}</div>
                <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
                  {FACTOR_KEYS.map((key) => (
                    <label key={key} className="space-y-1.5 text-xs text-secondary-text">
                      {key}
                      <input
                        type="number"
                        step="0.05"
                        className="h-10 w-full rounded-lg border border-border bg-surface px-3 text-sm text-foreground outline-none focus:border-cyan"
                        value={weights[key] ?? ''}
                        onChange={(event) => setWeights((prev) => ({ ...prev, [key]: event.target.value }))}
                      />
                    </label>
                  ))}
                </div>
              </div>
            </div>
          ) : (
            <label className="block space-y-2 text-xs font-medium text-secondary-text">
              {copy.tabYaml}
              <textarea
                className="min-h-80 w-full rounded-xl border border-border bg-surface px-3 py-2 font-mono text-xs leading-5 text-foreground outline-none focus:border-cyan"
                value={yamlText}
                onChange={(event) => setYamlText(event.target.value)}
              />
            </label>
          )}

          {issueErrors.length > 0 ? (
            <InlineAlert variant="danger" message={
              <ul className="list-disc pl-4">
                {issueErrors.map((issue) => <li key={issue.code}>{issue.message}</li>)}
              </ul>
            } />
          ) : null}
          {issueWarnings.length > 0 ? (
            <InlineAlert variant="warning" message={
              <ul className="list-disc pl-4">
                {issueWarnings.map((issue) => <li key={issue.code}>{issue.message}</li>)}
              </ul>
            } />
          ) : null}
          {error ? <InlineAlert variant="danger" message={error} /> : null}

          <p className="text-xs leading-5 text-secondary-text">{copy.yamlHint}</p>

          <div className="flex items-center justify-between gap-3 pt-2">
            <div>
              {isEdit ? (
                <Button variant="danger-subtle" size="sm" onClick={() => setConfirmDelete(true)} disabled={saving}>
                  {copy.deleteStrategy}
                </Button>
              ) : null}
            </div>
            <div className="flex gap-3">
              <Button variant="secondary" onClick={onClose} disabled={saving}>{language === 'zh' ? '取消' : 'Cancel'}</Button>
              <Button onClick={() => void handleSave()} isLoading={saving} loadingText={copy.saving} disabled={saving}>
                {copy.saveStrategy}
              </Button>
            </div>
          </div>
        </div>
      </Drawer>

      <ConfirmDialog
        isOpen={confirmDelete}
        title={copy.deleteConfirmTitle}
        message={copy.deleteConfirmMessage.replace('{name}', editing?.id ?? '')}
        confirmText={copy.deleteStrategy}
        isDanger
        onConfirm={() => void handleDelete()}
        onCancel={() => setConfirmDelete(false)}
      />
    </>
  );
};
