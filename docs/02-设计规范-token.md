# 设计规范与 Token

本项目**正式放弃 Tailwind/shadcn 全量改造**（见 `00-规格基线与偏差登记.md` D-07），以 `web/src/styles/globals.css` 中的自定义 CSS 变量为权威。视觉基准是 `output/ai-ui-prototype.html` 与 11 张截图。

## 权威 token

```css
:root {
  --brand: #3B6EF5;        /* 主色，实测原型值，非背景描述中的 #4E6BFF */
  --brand-dark: #2D59D0;
  --brand-light: #EAF0FF;
  --brand-soft: #F5F8FF;
  --teal: #12A981;
  --ink: #1F2430;
  --muted: #667085;
  --faint: #98A2B3;
  --line: #E6E8F0;
  --line-soft: #F0F1F6;
  --bg: #F6F7FB;
  --card: #FFFFFF;
  --surface: #FCFCFF;
  --success: #12B76A;  --success-bg: #E9F8F0;
  --warning: #F79009;  --warning-bg: #FFF6E8;
  --danger: #F04438;   --danger-bg: #FEF0EF;
  --radius: 14px;      /* 卡片圆角，原型实测值，非 12px */
  --shadow: 0 6px 24px rgba(31,36,48,.06);
  --shadow-lg: 0 16px 48px rgba(31,36,48,.12);
}
```

## 深色模式

`html.dark` 覆盖上述变量：深色背景、浅色文字、降低饱和度的高亮色。主题三态（浅色/深色/跟随系统）通过 `ThemeProvider` 切换 `html.dark` 类，设置持久化到用户表 `user_settings.theme`。

关键覆盖：`--bg` / `--card` / `--surface` 转深，`--ink` 转浅，`--line` 转灰，`--brand` 提亮以保证对比度。设置页、工作室首页/列表是深色走查重点。

## 字号 / 间距 / 圆角 / 阴影刻度

- 字号：11（徽标）、12（辅助）、13（正文）、14（按钮）、15（段落）、17（品牌）、30（门户标题）、42（登录主标题）。
- 间距：4 / 6 / 8 / 10 / 12 / 14 / 16 / 18 / 22 / 24 / 28 / 34 / 40 / 56。
- 圆角：8（小控件）、10（徽标/按钮）、12（气泡）、14（卡片）、16（窗口）、999（药丸）。
- 阴影：`--shadow`（卡片）、`--shadow-lg`（弹窗/悬浮）。

## Icon 规范

原型里的 SVG sprite（`ai-ui-prototype.html` 374–411 行）内联到 `index.html`，前端通过 `<Icon name>` + `<use>` 引用，零外部依赖、1:1 还原。`lucide-react` 仅用于后续新增图标。

## 组件原子类清单

`auth-page` / `auth-visual` / `auth-form-wrap` / `auth-card`、`top-nav` / `top-nav-item`、`portal-page` / `system-tile`、`stat-grid` / `stat-card`、`kb-grid` / `kb-card`、`settings-section` / `setting-row`、`theme-cards` / `theme-card`、`admin-table` / `modal-backdrop`。

注册页因字段较多，用 `register-card` 附加类压缩间距，适配 900px 视口高度。
