/**
 * 工作室模型参数的前端契约。
 *
 * 与后端 `app/core/model_params.py` 的 ModelParams 保持一致：
 * 默认值、取值范围和中文名称只在这里定义一处，避免前后端各写一套产生漂移。
 * 调整后端上限时，必须同步修改这里的 max_tokens.max。
 */
export interface ModelParamRule {
  label: string;
  min: number;
  max: number;
  step: number;
  default: number;
}

export const MODEL_PARAM_RULES = {
  temperature: { label: "温度", min: 0, max: 1.5, step: 0.1, default: 0.7 },
  top_p: { label: "top_p", min: 0.05, max: 1, step: 0.05, default: 0.9 },
  max_tokens: { label: "最大 token", min: 64, max: 32768, step: 1, default: 2048 },
} as const satisfies Record<string, ModelParamRule>;

export type ModelParamKey = keyof typeof MODEL_PARAM_RULES;

export const DEFAULT_PARAM_VALUES = Object.fromEntries(
  Object.entries(MODEL_PARAM_RULES).map(([key, rule]) => [key, String(rule.default)]),
) as Record<ModelParamKey, string>;

/**
 * 把后端 models.params（可能夹带 supports_thinking 等元数据）转成表单值。
 * 没有显式配置或值非法时回退到系统默认，保证下拉框永远有值。
 */
export function paramsFromModel(params: Record<string, unknown> | undefined): Record<ModelParamKey, string> {
  const result = { ...DEFAULT_PARAM_VALUES };
  if (!params) return result;
  for (const key of Object.keys(MODEL_PARAM_RULES) as ModelParamKey[]) {
    const raw = params[key];
    if (raw === undefined || raw === null || raw === "") continue;
    const value = typeof raw === "number" ? raw : Number(raw);
    if (Number.isFinite(value)) result[key] = String(value);
  }
  return result;
}

/** 校验单个字段；返回中文错误提示或 null。 */
export function validateParam(key: ModelParamKey, raw: string): string | null {
  const rule = MODEL_PARAM_RULES[key];
  // label 可能以英文结尾（如「最大 token」），与中文提示之间留空格避免读成「token不能」。
  if (raw.trim() === "") return `${rule.label} 不能为空`;
  const value = Number(raw);
  if (!Number.isFinite(value)) return `${rule.label} 必须是数字`;
  if (value < rule.min) return `${rule.label} 不能小于 ${rule.min}`;
  if (value > rule.max) return `${rule.label} 不能超过 ${rule.max}`;
  return null;
}

/** 提交前校验全部字段；返回第一条错误或 null。 */
export function validateAllParams(params: Record<string, string>): string | null {
  for (const key of Object.keys(MODEL_PARAM_RULES) as ModelParamKey[]) {
    const error = validateParam(key, params[key] ?? "");
    if (error) return error;
  }
  return null;
}
