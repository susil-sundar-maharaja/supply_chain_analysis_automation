# Dashboard Design System

This document specifies the M7 Streamlit dashboard's visual and interaction system, including the M8 AI Insights page. The existing AI Insights experience is a filter form with manual generation and saved findings. Authoritative project status and roadmap are maintained in [PROJECT_ROADMAP.md](PROJECT_ROADMAP.md). CHATBOT-M1 through CHATBOT-M5 are completed. The runtime agent harness is planned across AGENT-M1..AGENT-M8 (PRD §16.2–§16.5). This documentation alignment does not authorize UI implementation, custom CSS, dependencies, or unapproved provider calls.

## 1. Design Goals

The dashboard should feel like a professional B2B manufacturing analytics product: clean, calm, information-dense, credible, accessible, and audit-friendly. Visual decoration must never compete with operational meaning. Favor clear hierarchy, restrained color, consistent spacing, and explicit data status.

## 2. Color Tokens

| Token | Value | Intended use |
| --- | --- | --- |
| Primary | `#17324D` | Navigation, major headings, selected controls, authoritative emphasis |
| Secondary | `#3F6B8A` | Secondary series, supporting controls, subdued emphasis |
| Accent | `#0F766E` | Active analytical highlights and selected non-status accents |
| Success | `#15803D` | Confirmed successful or healthy state |
| Warning | `#B45309` | Attention required without confirmed failure |
| Error | `#B42318` | Failed, rejected, or quarantined state |
| Info | `#2563EB` | Neutral information and in-progress state |
| Background | `#F5F7FA` | Main application background |
| Surface | `#FFFFFF` | Cards, panels, tables, and chart surfaces |
| Subtle Surface | `#EEF2F6` | Secondary grouping and quiet row treatment |
| Primary Text | `#17202A` | Main readable text |
| Muted Text | `#5B6775` | Secondary labels and helper text |
| Border | `#D6DCE4` | Dividers, table rules, and control boundaries |

Semantic colors are reserved for meaning. Primary, secondary, and accent colors should not falsely imply success, warning, or failure.

## 3. Accessibility

- Target WCAG AA contrast for text and essential controls.
- Never communicate state through color alone; pair color with a text label and, where useful, an icon.
- Provide clearly visible keyboard focus states.
- Keep chart labels, axes, legends, and hover values readable.
- Do not rely on red versus green alone; add shape, label, icon, or pattern distinctions.
- Preserve meaning at common browser zoom levels and when cards or filters wrap.

## 4. Typography

Use the practical system stack:

```text
"Segoe UI", system-ui, -apple-system, BlinkMacSystemFont, Roboto, Arial, sans-serif
```

Do not bundle font files or require remote fonts. Use semibold weight for headings and KPI values, regular weight for body text, and medium weight for labels. Body line height should normally be 1.4-1.6; compact labels may use approximately 1.3.

## 5. Type Scale

| Role | Size | Typical weight |
| --- | --- | --- |
| Page title | 32 px | 600-700 |
| H1 | 24 px | 600-700 |
| H2 | 20 px | 600 |
| H3 | 16 px | 600 |
| Body | 14-16 px | 400 |
| Caption/helper | 12-13 px | 400-500 |

Do not shrink analytical content merely to fit more elements on screen.

## 6. Spacing

Use the spacing scale `4, 8, 12, 16, 24, 32 px`. Use 4-8 px within tightly related label/value groups, 12-16 px within components, and 24-32 px between major sections. Avoid arbitrary values unless a documented layout constraint requires one.

## 7. Shape and Elevation

- Use 6-8 px corner radii for controls, cards, and panels.
- Use 1 px neutral borders for structure.
- Use restrained, low-opacity shadows only when they clarify stacking or grouping.
- Avoid excessive gradients, glass effects, oversized rounding, and decorative elevation.

## 8. Application Shell

The shell contains:

- A sidebar for primary page navigation.
- A top page header with title and concise page purpose.
- The current or latest run status.
- The last successful refresh timestamp.
- A consistent global-filter region.

Run status and data freshness must remain visible without dominating analytical content.

## 9. Navigation

Use these eight pages in this order:

1. Executive Overview
2. Manufacturing
3. Inventory
4. Delivery and Freight
5. Customer and Product
6. Data Quality
7. AI Insights
8. Run History

Use short labels consistently. The selected page must be visually and programmatically identifiable.

## 10. KPI Cards

Each KPI card should support:

- A short unambiguous label.
- The primary value and unit.
- A period comparison or delta only when methodologically valid.
- Numerator, denominator, or exclusion context where relevant.
- A semantic status only when an approved threshold gives it meaning.

Cards should share height and alignment within a row when practical. Avoid decorative cards that do not communicate an actionable metric or status.

## 11. Filters

Global filters, where applicable, are date, plant, warehouse, customer, product category, and carrier.

- Keep the layout compact and predictable.
- Show the active filter state near the analytical content.
- Use sensible defaults, normally the latest valid period or all applicable dimensions.
- Provide Apply and Reset behavior where immediate reruns would be expensive or confusing.
- Preserve valid filter context when moving between related pages when technically safe.

## 12. Tables

- Use clear, concise headers and include units in headers or adjacent metadata.
- Right-align numeric measures; use consistent decimal precision.
- Display timestamps in a consistent documented timezone and readable format.
- Paginate or virtualize long results when supported.
- Allow horizontal scrolling for genuinely wide tables instead of crushing columns or reducing text excessively.
- Preserve run, filter, and drill-down context so exported or inspected rows remain interpretable.

## 13. Charts and Plotly

- Use consistent semantic colors across pages.
- Label axes with measure and unit.
- Keep legends readable and order categories deliberately.
- Provide informative hover text with value, unit, period, and relevant dimension.
- Do not use unnecessary 3D charts.
- Avoid dual axes unless the relationship cannot be communicated clearly otherwise.
- Use a zero baseline when the analytical meaning requires magnitude comparison.
- Do not use rainbow palettes.
- Use accessible category distinctions and avoid more simultaneous series than the chart can explain.
- Pair important charts with a supporting drill-down or reconciliation table.

## 14. Status Badges

Every badge uses text plus semantic color; icons are optional reinforcement.

| State | Treatment |
| --- | --- |
| `RECEIVED` | Info; accepted and awaiting downstream processing |
| `VALIDATING` | Info; in progress |
| `TRANSFORMING` | Info; in progress |
| `LOADING` | Info; in progress |
| `ANALYTICS_READY` | Success; deterministic analytics available |
| `AI_PENDING` | Warning or info; analytics valid, optional AI incomplete |
| `COMPLETED` | Processing ended; analytics valid, but AI may have failed or been skipped |
| `DUPLICATE` | Neutral/subtle; content already registered |
| `REJECTED` | Error; deterministic input or DQ rejection |
| `FAILED` | Error; technical failure requiring recovery or investigation |

All listed states are implemented. The dashboard recognizes `ANALYTICS_READY`, `AI_PENDING`, and `COMPLETED` as analytics-ready states; generation outcome is shown separately from the run badge.

## 15. Data Quality Indicators

- **Info:** An observation or advisory flag that does not make the record unsafe.
- **Warning:** A material concern requiring review while the record may remain usable.
- **Error/quarantine:** An unsafe record or failed invariant excluded from authoritative loading.

Always combine severity color with a written label and reason code. Counts should link or drill down to the affected rules and records where authorized.

## 16. AI Insight Panel

AI content must be visually distinct from authoritative KPI cards and tables. Show:

- An explicit `AI advisory` label.
- Generation timestamp and associated ingestion run.
- Structured findings rather than one uncontrolled text block.
- Supporting saved KPI or DQ evidence references where available.
- Caveat and uncertainty language when evidence is limited.
- A manual `Generate Insights` action. A matching saved successful request is reused without another provider call.
- Saved filter scope, evidence snapshot timestamp, generation timestamp, and associated run; label an insight as historical when the current filters differ.
- Authoritative KPI values and units only from saved M6 evidence references, never from generated wording.

Never imply that AI output is authoritative data or that it changed a KPI, DQ decision, or source record.

### Conversational AI Insights & Runtime Agent Harness Interface (PRD §16.2–§16.5)

Preserve the existing design tokens, eight-page navigation and accessibility
standards. CHATBOT-M1 through CHATBOT-M5 are complete. The runtime agent harness
(CHATBOT-M5H) is partitioned into milestones AGENT-M1..AGENT-M8, with AGENT-M9 acceptance.
Evolve the AI Insights entry experience into a structured Streamlit chat interface
backed by the LangGraph runtime harness, question composer, and example prompts.
Keep legacy saved M8 findings/evidence accessible in a read-only history subview;
that durable generation history is distinct from the session-only conversation.

- Show resolved customer/carrier IDs with local display names (tokenized during LLM
  inference and detokenized only at final render), explicit date range, metric date
  basis, priority and effective filters in editable context chips. Explicit turn scope
  overrides valid inherited context. Max 1 clarification question per turn; max 2
  consecutive clarification turns before returning safe fallback.
- Support evidence-backed diagnosis and improvement responses for all twenty KPIs
  using code recipes and `action_catalog`: observations → possible/supported contributors →
  feasible advisory actions → measurable follow-up. AI cannot invent causes.
- Carrier recommendations follow approved rules (PRD §16.3): customer + route + carrier
  grouping; primary metric is cost per kg (`freight_cost` / total kg shipped), always
  shown first with priority; basis is latest 10 shipments per group with date range shown
  and 6-month stale warning. Carriers with zero shipments are excluded. Top 3 carriers
  ranked for cost, speed, and OTIF with evidence IDs. Supersedes earlier minimum 30
  shipments, 70% coverage floor, and strata standardization defaults.
- Keep evidence tables/expanders readable on desktop/mobile, with currency-neutral
  units, snapshot capture time, associated ready-run context and code-generated evidence IDs
  (`E1`, `E2`, ...). Expose 3/6/12-month coverage and gaps; do not imply missing periods are zero.
- Clear conversation removes session transcript/evidence; reset context clears
  inherited filters without suggesting deletion of business data or saved M8 history.
  Explain session lifetime and external Groq processing; offer deterministic-only
  local controls. Do not persist transcripts or send raw records to the LLM.

| Planned state | Visible behavior |
| --- | --- |
| Ambiguous request | Ask for a specific customer/carrier/period/unit choice before analysis |
| Insufficient comparison evidence | Show available descriptive evidence and why ranking/recommendation is unavailable |
| Unavailable/partial history | Show available dates/gaps and label partial windows; offer an explicit scope change |
| Unsupported scope | Explain the unsupported filter/operation and allow a supported choice |
| Interpreter unavailable | Do not guess a request; preserve prior answers and offer local KPI/entity/date controls |
| Advisory provider error | Retain freshly computed tables; show a safe explicit retry without automatic replay |
| Budget/query limit | Explain the limit and offer narrowing; no partial ranking or hidden resubmission |
| New data committed | Recompute on the next submitted turn; disclose changed freshness and keep earlier answers historical |

Loading text must identify the real stage without invented progress. Refresh,
navigation and rerenders must make no new provider requests. Preserve keyboard
focus, labeled controls, screen-readable status and readable horizontally scrolling
tables. No cross-session transcript or context reuse. These behaviors require
future mocked UI/interaction verification; they are not current acceptance claims.
Detailed contracts and milestone coverage remain in the
[chatbot plan](AI_ANALYTICS_CHATBOT_PLAN.md).

## 17. Empty States

- **No data yet:** Explain that no successful analytical load exists and direct the user to run status or folder intake guidance.
- **No matching filters:** State that the current filters return no records and offer a reset action.
- **No DQ issues:** Confirm the selected scope has no recorded issues; do not imply that validation was skipped.
- **No AI insight yet:** Preserve deterministic analytics, distinguish no eligible analytics-ready run (`ANALYTICS_READY`, `AI_PENDING`, or `COMPLETED`) from no saved insight, and offer the manual generation action only when a run is eligible.

Every empty state should state what is known and provide one safe next action.

## 18. Loading States

Use accurate loading text such as `Loading validated KPI data` or `Refreshing run status`. Use a spinner or skeleton only for genuine work. Do not display fake percentages or invented progress.

## 19. Error States

State what failed, what data remains valid, and the safe next action. Preserve the last successful analytical state when appropriate. Never expose secrets, raw stack traces, connection strings, or internal credentials.

## 20. Stale Data

When current processing is incomplete or failed, show the last successful run and refresh timestamp. Mark displayed results as stale relative to the current attempt without hiding still-valid historical analytics.

## 21. Responsive Behavior

- KPI cards wrap into fewer columns.
- Filter controls stack in a usable order.
- Charts retain readable axes and legends.
- Wide tables scroll horizontally.
- Controls retain adequate click/touch targets.
- Never solve constrained width with unusably small text.

## 22. Streamlit-Specific Rules

- Prefer native Streamlit layout and theme APIs first.
- Use custom CSS sparingly and only through stable, reviewed selectors.
- Avoid fragile selectors generated from transient DOM structure.
- Separate database access and query contracts from rendering code.
- Cache database reads deliberately, not automatically.
- Current SQLite ordinary pages reopen a guarded snapshot per render and bypass legacy TTL caches. The existing AI page closes short evidence/history reads before inference. Planned chat recomputes on submission without cross-turn result caching; any later cache requires a commit-aware identity, not file mtime or latest run status alone.
- Do not add a frontend dependency without a demonstrated need and milestone approval.

## 23. Design Consistency Checklist

- [ ] Page uses the defined colors, type scale, spacing, and component treatments.
- [ ] Current run and data freshness are clear.
- [ ] Filters and units are visible and unambiguous.
- [ ] KPI values expose necessary denominator or exclusion context.
- [ ] Charts use consistent colors, labels, units, legends, and hover details.
- [ ] Tables remain readable and preserve drill-down context.
- [ ] Status and DQ severity are not communicated by color alone.
- [ ] Empty, loading, stale, and error states are truthful and actionable.
- [ ] AI content is clearly advisory and separate from authoritative metrics.
- [ ] Layout remains usable at narrower widths and common browser zoom levels.
