<script setup>
import { ref, onMounted, computed } from 'vue'
import { api, MEAL_LABEL } from '../api.js'

const stats = ref(null)
const tickets = ref([])
const recipes = ref([])
const rules = ref([])
const error = ref('')
const loading = ref(true)
const tab = ref('tickets')

const passRate = computed(() => {
  const s = stats.value
  if (!s || !s.plan_count) return '—'
  return (((s.plan_count - s.degraded_count) / s.plan_count) * 100).toFixed(1) + '%'
})

const handoffRate = computed(() => {
  const s = stats.value
  if (!s || !s.safety_hits) return '—'
  return ((s.handoff_hits / s.safety_hits) * 100).toFixed(1) + '%'
})

async function load() {
  loading.value = true
  error.value = ''
  try {
    const [s, t, r, ru] = await Promise.all([
      api.adminStats(),
      api.tickets(),
      api.recipes(),
      api.safetyRules(),
    ])
    stats.value = s
    tickets.value = t
    recipes.value = r
    rules.value = ru
  } catch (e) {
    error.value = e.message
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="ops">
    <div class="tiles">
      <div class="tile dark">
        <span class="panel-label">计划可用率</span>
        <div class="tile-num">{{ passRate }}</div>
        <div class="tile-sub">未降级比例 · 共 {{ stats?.plan_count ?? 0 }} 份计划</div>
      </div>
      <div class="tile">
        <span class="panel-label">降级次数</span>
        <div class="tile-num">{{ stats?.degraded_count ?? 0 }}</div>
        <div class="tile-sub">两次校验未过 → 营养师模板</div>
      </div>
      <div class="tile">
        <span class="panel-label">护栏命中</span>
        <div class="tile-num">{{ stats?.safety_hits ?? 0 }}</div>
        <div class="tile-sub">转人工占比 {{ handoffRate }}</div>
      </div>
      <div class="tile">
        <span class="panel-label">平均日热量</span>
        <div class="tile-num">{{ stats?.avg_kcal ?? 0 }}<small>kcal</small></div>
        <div class="tile-sub">七天总量 / 7 的均值</div>
      </div>
    </div>

    <div class="panel card">
      <div class="panel-bar">
        <div class="tabs">
          <button :class="{ on: tab === 'tickets' }" @click="tab = 'tickets'">转人工工单</button>
          <button :class="{ on: tab === 'rules' }" @click="tab = 'rules'">安全规则</button>
          <button :class="{ on: tab === 'recipes' }" @click="tab = 'recipes'">食谱库</button>
          <button :class="{ on: tab === 'plans' }" @click="tab = 'plans'">最近计划</button>
        </div>
        <button class="btn btn-ghost" :disabled="loading" @click="load">{{ loading ? '刷新中' : '刷新' }}</button>
      </div>

      <p v-if="error" class="inline-error">{{ error }}</p>

      <div v-if="tab === 'tickets'" class="table-wrap">
        <table class="tbl">
          <thead>
            <tr><th>工单号</th><th>会话</th><th>风险</th><th>状态</th><th>创建时间</th></tr>
          </thead>
          <tbody>
            <tr v-for="t in tickets" :key="t.ticket_id">
              <td class="mono">{{ t.ticket_id }}</td>
              <td class="mono dim">{{ t.session_id }}</td>
              <td><span class="tag" :class="t.risk_level >= 3 ? 'warn' : ''">L{{ t.risk_level }}</span></td>
              <td>{{ ['待处理', '处理中', '已回复', '已关闭'][t.status] }}</td>
              <td class="mono dim">{{ t.created_at }}</td>
            </tr>
            <tr v-if="!tickets.length">
              <td colspan="5" class="empty">还没有转人工工单。去 AI 私教问一句「我怀孕了能做 16:8 吗」试试。</td>
            </tr>
          </tbody>
        </table>
      </div>

      <div v-else-if="tab === 'rules'" class="table-wrap">
        <table class="tbl">
          <thead>
            <tr><th>规则</th><th>风险</th><th>动作</th><th>关键词</th></tr>
          </thead>
          <tbody>
            <tr v-for="r in rules" :key="r.rule_id">
              <td>{{ r.rule_name }}</td>
              <td><span class="tag" :class="r.risk_level >= 3 ? 'warn' : 'leaf'">L{{ r.risk_level }}</span></td>
              <td>{{ r.action === 1 ? '拦截转人工' : '追加提示' }}</td>
              <td class="kw">{{ r.keywords.join(' · ') }}</td>
            </tr>
          </tbody>
        </table>
      </div>

      <div v-else-if="tab === 'recipes'" class="table-wrap">
        <table class="tbl">
          <thead>
            <tr><th>ID</th><th>菜品</th><th>餐次</th><th>标准热量</th><th>分量</th><th>标签</th></tr>
          </thead>
          <tbody>
            <tr v-for="r in recipes" :key="r.id">
              <td class="mono dim">{{ r.id }}</td>
              <td>{{ r.name }}</td>
              <td>{{ MEAL_LABEL[r.meal_type] }}</td>
              <td class="mono">{{ r.kcal }}</td>
              <td class="dim small">{{ r.portion }}</td>
              <td>
                <span v-for="t in r.tags" :key="t" class="mini">{{ t }}</span>
                <span v-if="!r.tags.length" class="dim">—</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <div v-else class="table-wrap">
        <table class="tbl">
          <thead>
            <tr><th>计划号</th><th>方案</th><th>七天总量</th><th>来源</th><th>创建时间</th></tr>
          </thead>
          <tbody>
            <tr v-for="p in stats?.recent_plans || []" :key="p.plan_no">
              <td class="mono">{{ p.plan_no }}</td>
              <td><span class="tag">{{ p.scheme }}</span></td>
              <td class="mono">{{ p.total_kcal }} kcal</td>
              <td>
                <span class="tag" :class="p.degraded ? 'warn' : 'leaf'">{{ p.degraded ? '降级' : '正常' }}</span>
              </td>
              <td class="mono dim">{{ p.created_at }}</td>
            </tr>
            <tr v-if="!(stats?.recent_plans || []).length">
              <td colspan="5" class="empty">还没有生成过计划。</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </div>
</template>

<style scoped>
.ops {
  display: grid;
  gap: 22px;
}

.tiles {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 14px;
}

.tile {
  background: var(--paper-2);
  border: 1px solid var(--line);
  padding: 18px 20px;
  box-shadow: var(--shadow-card);
}

.tile.dark {
  background: var(--ink);
  border-color: var(--ink);
  color: var(--paper-2);
}

.tile.dark .panel-label {
  color: var(--lemon);
}

.tile-num {
  font-family: var(--f-display);
  font-size: 34px;
  font-weight: 300;
  line-height: 1.1;
  margin-top: 8px;
  letter-spacing: -0.02em;
}

.tile.dark .tile-num {
  color: var(--lemon);
}

.tile-num small {
  font-family: var(--f-mono);
  font-size: 10px;
  color: var(--ink-faint);
  margin-left: 6px;
}

.tile-sub {
  font-size: 11px;
  color: var(--ink-faint);
  margin-top: 6px;
  line-height: 1.5;
}

.tile.dark .tile-sub {
  color: #a9b6a8;
}

.panel {
  padding: 0;
  overflow: hidden;
}

.panel-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 14px 20px;
  border-bottom: 1px solid var(--ink);
  background: var(--paper-2);
}

.tabs {
  display: flex;
  gap: 4px;
  flex-wrap: wrap;
}

.tabs button {
  background: none;
  border: none;
  padding: 7px 14px;
  font-family: var(--f-mono);
  font-size: 10.5px;
  letter-spacing: 0.1em;
  color: var(--ink-faint);
  transition: background 0.18s, color 0.18s;
}

.tabs button.on {
  background: var(--ink);
  color: var(--lemon);
}

.tabs button:hover:not(.on) {
  background: rgba(233, 200, 70, 0.25);
  color: var(--ink);
}

.table-wrap {
  overflow-x: auto;
}

.tbl {
  width: 100%;
  border-collapse: collapse;
  min-width: 640px;
}

.tbl th {
  text-align: left;
  font-family: var(--f-mono);
  font-size: 9.5px;
  letter-spacing: 0.14em;
  text-transform: uppercase;
  color: var(--ink-faint);
  font-weight: 400;
  padding: 12px 20px;
  border-bottom: 1px solid var(--line);
}

.tbl td {
  padding: 12px 20px;
  border-bottom: 1px solid var(--line);
  font-size: 12.5px;
  vertical-align: middle;
}

.tbl tbody tr:hover {
  background: rgba(233, 200, 70, 0.12);
}

.mono {
  font-family: var(--f-mono);
  font-size: 11px;
}

.dim {
  color: var(--ink-faint);
}

.small {
  font-size: 11px;
}

.kw {
  font-size: 11px;
  color: var(--ink-soft);
}

.mini {
  display: inline-block;
  font-family: var(--f-mono);
  font-size: 9.5px;
  padding: 1px 7px;
  margin: 2px 4px 2px 0;
  border: 1px solid var(--line-strong);
  color: var(--ink-soft);
}

.empty {
  padding: 32px 20px !important;
  color: var(--ink-faint);
  font-size: 12px;
  text-align: center;
}

.inline-error {
  margin: 0;
  padding: 14px 20px;
  font-size: 12px;
  color: var(--clay);
}

@media (max-width: 1000px) {
  .tiles {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
