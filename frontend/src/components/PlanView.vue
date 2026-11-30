<script setup>
import { ref, computed, watch } from 'vue'
import { MEAL_LABEL, SCHEMES } from '../api.js'

const props = defineProps({
  plan: { type: Object, default: null },
  loading: { type: Boolean, default: false },
  error: { type: String, default: '' },
  profile: { type: Object, default: null },
})
const emit = defineEmits(['generate', 'go-profile'])

const scheme = ref('16:8')
const startDate = ref(new Date(Date.now() + 86400000).toISOString().slice(0, 10))
const activeDay = ref(1)

watch(
  () => props.plan,
  (p) => {
    if (p) activeDay.value = 1
  },
)

const dayKcal = computed(() => props.plan?.days?.find((d) => d.day_index === activeDay.value))
const maxKcal = computed(() => Math.max(...(props.plan?.days || []).map((d) => d.total_kcal), 1))
const target = computed(() => props.plan?.validation?.kcal_target || 0)

const sourceTag = computed(() => {
  const s = props.plan?.llm_source
  if (s === 'api') return { text: 'DeepSeek 生成', cls: 'leaf' }
  if (s === 'rule') return { text: '规则兜底生成', cls: 'warn' }
  if (s === 'template') return { text: '营养师模板降级', cls: 'warn' }
  if (s === 'cached') return { text: '幂等命中（缓存）', cls: '' }
  return { text: '未知来源', cls: '' }
})

function pct(d) {
  return target.value ? Math.min(100, Math.round((d / (target.value * 1.25)) * 100)) : 0
}
</script>

<template>
  <div class="plan-wrap">
    <!-- 未生成：方案选择 -->
    <div v-if="!plan" class="selector">
      <div class="card scheme-card">
        <span class="panel-label">Step 02a / 选择断食方案</span>
        <h2 class="section-title">先定节奏，再排三餐</h2>
        <div class="scheme-grid">
          <button
            v-for="s in SCHEMES"
            :key="s.id"
            type="button"
            class="scheme"
            :class="{ on: scheme === s.id }"
            @click="scheme = s.id"
          >
            <span class="scheme-label">{{ s.label }}</span>
            <span class="scheme-desc">{{ s.desc }}</span>
            <span class="scheme-level">{{ s.level }}</span>
          </button>
        </div>

        <div class="start-row">
          <div class="field">
            <label>开始日期</label>
            <input v-model="startDate" class="input" type="date" />
          </div>
          <div class="start-actions">
            <button v-if="!profile" class="btn btn-ghost" @click="emit('go-profile')">先完成建档</button>
            <button class="btn" :disabled="loading || !profile" @click="emit('generate', { scheme, startDate })">
              {{ loading ? '生成中…' : '生成七天计划' }}
            </button>
          </div>
        </div>

        <p v-if="!profile" class="inline-warn">还没有健康档案。生成前必须建档，否则无法排除过敏与忌口。</p>
        <p v-if="error" class="inline-error">{{ error }}</p>
      </div>

      <div class="card pipeline-card">
        <span class="panel-label">LangGraph · 状态机</span>
        <ol class="pipeline">
          <li><span>01</span>load_profile 校验档案完整性</li>
          <li><span>02</span>build_constraint 热量区间 + 黑名单 + 进食窗口</li>
          <li><span>03</span>retrieve_recipe 召回后按禁忌硬过滤</li>
          <li><span>04</span>generate_plan 模型只选菜，分量由系统缩放</li>
          <li><span>05</span>validate Pydantic 结构 + 热量复算</li>
          <li class="loop"><span>↺</span>不通过 → 错误回填，最多重试 2 次</li>
          <li class="degrade"><span>!</span>仍不通过 → 降级营养师模板</li>
          <li><span>06</span>persist 落库 + 幂等命中</li>
        </ol>
      </div>
    </div>

    <!-- 已生成：手账式七天表 -->
    <div v-else class="result">
      <div class="result-bar">
        <div class="plan-meta">
          <span class="tag">{{ plan.scheme }}</span>
          <span class="tag" :class="sourceTag.cls">{{ sourceTag.text }}</span>
          <span class="tag">耗时 {{ plan.elapsed_ms }} ms</span>
          <span class="plan-no">{{ plan.plan_no }}</span>
        </div>
        <button
          class="btn btn-ghost"
          :disabled="loading"
          @click="emit('generate', { scheme: plan.scheme, startDate })"
        >
          {{ loading ? '重新生成中…' : '换一批方案' }}
        </button>
      </div>

      <div class="ledger card">
        <table class="table">
          <thead>
            <tr>
              <th class="col-day">日期</th>
              <th v-for="mt in [1, 2, 3]" :key="mt">{{ MEAL_LABEL[mt] }}</th>
              <th class="col-sum">当日合计</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="d in plan.days"
              :key="d.day_index"
              :class="{ hl: activeDay === d.day_index }"
              @mouseenter="activeDay = d.day_index"
            >
              <td class="col-day">
                <span class="day-num">D{{ d.day_index }}</span>
                <span class="day-date">{{ d.date.slice(5) }}</span>
              </td>
              <td v-for="m in d.meals" :key="m.meal_type" class="meal-cell">
                <span class="meal-name">{{ m.recipe_name }}</span>
                <span class="meal-portion">{{ m.portion }}</span>
                <span class="meal-foot">
                  <b>{{ m.kcal }}</b> kcal
                  <em>{{ m.eat_window }}</em>
                </span>
              </td>
              <td class="col-sum">
                <span class="sum-num" :class="{ ok: Math.abs(d.total_kcal - target) / target < 0.08 }">{{ d.total_kcal }}</span>
                <span class="sum-sub">kcal</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <div class="side-grid">
        <div class="card chart-card">
          <span class="panel-label">每日热量 · 目标 {{ target }} kcal</span>
          <div class="bars">
            <div v-for="d in plan.days" :key="d.day_index" class="bar-cell" :class="{ on: activeDay === d.day_index }">
              <div class="bar-track">
                <div class="bar" :style="{ height: pct(d.total_kcal) + '%' }" />
                <div class="target-line" :style="{ bottom: pct(target) + '%' }" />
              </div>
              <span class="bar-label">{{ d.day_index }}</span>
            </div>
          </div>
          <div class="chart-foot">
            <span><i class="swatch" />每日热量</span>
            <span><i class="swatch line" />目标值</span>
          </div>
        </div>

        <div class="card report-card">
          <span class="panel-label">validate · 三项硬约束</span>
          <ul class="checks">
            <li :class="plan.validation.passed ? 'ok' : 'bad'">
              <span>热量区间</span>
              <em>{{ plan.validation.kcal_actual }} / {{ target }} kcal</em>
            </li>
            <li :class="!plan.validation.errors.length ? 'ok' : 'bad'">
              <span>禁忌与结构</span>
              <em>{{ plan.validation.errors.length ? plan.validation.errors.length + ' 项未通过' : '全部通过' }}</em>
            </li>
            <li :class="plan.validation.degraded ? 'bad' : 'ok'">
              <span>生成来源</span>
              <em>{{ plan.validation.degraded ? '已降级模板' : '模型直接产出' }}</em>
            </li>
            <li>
              <span>回环重试</span>
              <em>{{ plan.validation.retries }} 次</em>
            </li>
          </ul>
          <div v-if="plan.validation.errors.length" class="err-box">
            <span class="panel-label">回环期记录的错误</span>
            <p v-for="(e, i) in plan.validation.errors.slice(0, 4)" :key="i">{{ e }}</p>
          </div>
          <p v-else class="ok-note">模型给出的菜全部落在候选清单内，热量由权威值复算后仍贴合区间。</p>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.plan-wrap {
  display: grid;
  gap: 24px;
}

.selector {
  display: grid;
  grid-template-columns: minmax(0, 1.6fr) minmax(0, 1fr);
  gap: 26px;
  align-items: start;
}

.scheme-card {
  padding: 26px 28px;
}

.section-title {
  font-size: 26px;
  margin: 8px 0 20px;
}

.scheme-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.scheme {
  text-align: left;
  background: var(--paper);
  border: 1px solid var(--line);
  padding: 16px 18px;
  border-radius: var(--radius);
  display: grid;
  gap: 4px;
  transition: transform 0.18s, border-color 0.18s, background 0.18s;
}

.scheme:hover {
  transform: translateY(-2px);
  border-color: var(--ink);
}

.scheme.on {
  background: var(--ink);
  border-color: var(--ink);
  color: var(--paper-2);
}

.scheme-label {
  font-family: var(--f-display);
  font-size: 26px;
  font-weight: 600;
  letter-spacing: -0.02em;
}

.scheme.on .scheme-label {
  color: var(--lemon);
}

.scheme-desc {
  font-size: 12px;
  color: var(--ink-soft);
}

.scheme.on .scheme-desc {
  color: #b9c7b8;
}

.scheme-level {
  font-family: var(--f-mono);
  font-size: 10px;
  letter-spacing: 0.1em;
  color: var(--ink-faint);
  margin-top: 4px;
}

.scheme.on .scheme-level {
  color: var(--leaf-light);
}

.start-row {
  display: flex;
  align-items: flex-end;
  gap: 24px;
  margin-top: 24px;
  padding-top: 20px;
  border-top: 1px solid var(--ink);
}

.start-row .field {
  flex: 1;
}

.start-actions {
  display: flex;
  gap: 10px;
}

.inline-warn {
  margin: 16px 0 0;
  font-size: 12px;
  color: var(--lemon-deep);
}

.inline-error {
  margin: 16px 0 0;
  font-size: 12.5px;
  color: var(--clay);
}

.pipeline-card {
  padding: 24px 26px;
  background: var(--paper-2);
}

.pipeline {
  list-style: none;
  margin: 16px 0 0;
  padding: 0;
  display: grid;
  gap: 1px;
  background: var(--line);
  border: 1px solid var(--line);
}

.pipeline li {
  display: grid;
  grid-template-columns: 30px 1fr;
  gap: 8px;
  background: var(--paper-2);
  padding: 10px 12px;
  font-size: 12px;
  color: var(--ink-soft);
  line-height: 1.6;
  transition: background 0.2s;
}

.pipeline li:hover {
  background: rgba(233, 200, 70, 0.18);
}

.pipeline li span {
  font-family: var(--f-mono);
  font-size: 10px;
  color: var(--lemon-deep);
  padding-top: 2px;
}

.pipeline li.loop span {
  color: var(--leaf);
}

.pipeline li.degrade span {
  color: var(--clay);
}

.pipeline li.loop,
.pipeline li.degrade {
  background: repeating-linear-gradient(
    -45deg,
    var(--paper-2),
    var(--paper-2) 6px,
    var(--paper-3) 6px,
    var(--paper-3) 12px
  );
}

/* ---------- 结果 ---------- */
.result {
  display: grid;
  gap: 20px;
}

.result-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
}

.plan-meta {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.plan-no {
  font-family: var(--f-mono);
  font-size: 10.5px;
  color: var(--ink-faint);
  letter-spacing: 0.04em;
}

.ledger {
  overflow-x: auto;
}

.table {
  width: 100%;
  border-collapse: collapse;
  min-width: 720px;
}

.table th {
  font-family: var(--f-mono);
  font-size: 10px;
  letter-spacing: 0.16em;
  text-transform: uppercase;
  color: var(--ink-faint);
  text-align: left;
  padding: 14px 18px;
  border-bottom: 1px solid var(--ink);
  font-weight: 400;
}

.table td {
  padding: 14px 18px;
  border-bottom: 1px solid var(--line);
  vertical-align: top;
}

.table tbody tr {
  transition: background 0.2s;
}

.table tbody tr:hover,
.table tbody tr.hl {
  background: rgba(233, 200, 70, 0.14);
}

.table tbody tr:last-child td {
  border-bottom: none;
}

.col-day {
  width: 110px;
}

.day-num {
  font-family: var(--f-display);
  font-size: 20px;
  display: block;
  line-height: 1.1;
}

.day-date {
  font-family: var(--f-mono);
  font-size: 10.5px;
  color: var(--ink-faint);
}

.meal-cell {
  display: table-cell;
}

.meal-name {
  display: block;
  font-weight: 700;
  font-size: 13.5px;
  line-height: 1.4;
}

.meal-portion {
  display: block;
  font-size: 11.5px;
  color: var(--ink-soft);
  margin-top: 2px;
}

.meal-foot {
  display: flex;
  align-items: baseline;
  gap: 6px;
  margin-top: 6px;
  font-family: var(--f-mono);
  font-size: 10.5px;
  color: var(--ink-faint);
}

.meal-foot b {
  font-size: 13px;
  color: var(--ink);
  font-weight: 500;
}

.meal-foot em {
  margin-left: auto;
  font-style: normal;
  color: var(--leaf);
}

.col-sum {
  width: 120px;
  text-align: right;
}

.sum-num {
  font-family: var(--f-display);
  font-size: 22px;
  display: block;
  line-height: 1.1;
  color: var(--clay);
}

.sum-num.ok {
  color: var(--leaf);
}

.sum-sub {
  font-family: var(--f-mono);
  font-size: 10px;
  color: var(--ink-faint);
}

.side-grid {
  display: grid;
  grid-template-columns: minmax(0, 1.1fr) minmax(0, 1fr);
  gap: 20px;
}

.chart-card,
.report-card {
  padding: 22px 24px;
}

.bars {
  display: grid;
  grid-template-columns: repeat(7, 1fr);
  gap: 10px;
  height: 190px;
  margin-top: 20px;
  align-items: end;
}

.bar-cell {
  display: grid;
  grid-template-rows: 1fr auto;
  gap: 8px;
  height: 100%;
}

.bar-track {
  position: relative;
  height: 100%;
  border-bottom: 1px solid var(--line-strong);
  display: flex;
  align-items: flex-end;
}

.bar {
  width: 100%;
  background: linear-gradient(180deg, var(--lemon), var(--lemon-deep));
  transform-origin: bottom;
  animation: grow-bar 0.6s cubic-bezier(0.22, 0.8, 0.3, 1) both;
  transition: background 0.2s;
}

.bar-cell.on .bar {
  background: linear-gradient(180deg, #8fb69a, var(--leaf));
}

.target-line {
  position: absolute;
  left: -3px;
  right: -3px;
  border-top: 1px dashed var(--clay);
  opacity: 0.7;
}

.bar-label {
  font-family: var(--f-mono);
  font-size: 10px;
  text-align: center;
  color: var(--ink-faint);
}

.chart-foot {
  display: flex;
  gap: 18px;
  margin-top: 16px;
  font-size: 11px;
  color: var(--ink-faint);
}

.chart-foot span {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.swatch {
  width: 12px;
  height: 12px;
  background: var(--lemon);
  display: inline-block;
}

.swatch.line {
  height: 0;
  border-top: 1px dashed var(--clay);
  background: none;
}

.checks {
  list-style: none;
  margin: 16px 0 0;
  padding: 0;
  display: grid;
  gap: 1px;
  background: var(--line);
  border: 1px solid var(--line);
}

.checks li {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  background: var(--paper-2);
  padding: 11px 14px;
  font-size: 12.5px;
}

.checks li em {
  font-style: normal;
  font-family: var(--f-mono);
  font-size: 11px;
  color: var(--ink-soft);
}

.checks li.ok em {
  color: var(--leaf);
}

.checks li.bad em {
  color: var(--clay);
}

.checks li.ok::before,
.checks li.bad::before {
  margin-right: 8px;
  font-family: var(--f-mono);
}

.err-box {
  margin-top: 16px;
  padding: 12px 14px;
  background: rgba(168, 68, 42, 0.06);
  border-left: 2px solid var(--clay);
}

.err-box p {
  margin: 6px 0 0;
  font-size: 11.5px;
  color: var(--clay);
  line-height: 1.6;
}

.ok-note {
  margin: 16px 0 0;
  font-size: 12px;
  color: var(--ink-faint);
  line-height: 1.7;
}

@media (max-width: 1000px) {
  .selector,
  .side-grid,
  .scheme-grid {
    grid-template-columns: 1fr;
  }
}
</style>
