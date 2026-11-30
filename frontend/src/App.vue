<script setup>
import { ref, onMounted, computed } from 'vue'
import { api } from './api.js'
import ProfileForm from './components/ProfileForm.vue'
import PlanView from './components/PlanView.vue'
import ChatPanel from './components/ChatPanel.vue'
import OpsPanel from './components/OpsPanel.vue'

const TABS = [
  { id: 'profile', idx: '01', label: '健康建档' },
  { id: 'plan', idx: '02', label: '七天计划' },
  { id: 'chat', idx: '03', label: 'AI 私教' },
  { id: 'ops', idx: '04', label: '运营看板' },
]

const tab = ref('profile')
const health = ref(null)
const userId = ref('u-' + Math.random().toString(36).slice(2, 8))
const profile = ref(null)
const plan = ref(null)
const planLoading = ref(false)
const planError = ref('')

const HEAD = computed(() => {
  if (tab.value === 'profile')
    return { eyebrow: 'Step 01 / Onboarding', title: '健康建档', desc: '录入身体数据、作息与禁忌。系统据此排除不可吃食材，并把进食窗口平移到你的真实作息上。' }
  if (tab.value === 'plan')
    return { eyebrow: 'Step 02 / Plan Generation', title: '七天计划', desc: 'LangGraph 状态机生成：确定性算热量，模型只选菜；校验不过最多回环两次，仍不过则降级营养师模板。' }
  if (tab.value === 'chat')
    return { eyebrow: 'Step 03 / AI Coach', title: 'AI 私教', desc: '入口护栏先判风险，高危直接转人工；常规问题走混合检索 + 多轮记忆，回答出口再做一次复核。' }
  return { eyebrow: 'Step 04 / Operations', title: '运营看板', desc: '计划可用率、降级次数、护栏命中与转人工工单——对齐营养师与运营后台的真实关注点。' }
})

const llmTag = computed(() => {
  if (!health.value) return { text: '连接中', cls: '' }
  if (health.value.llm_mode === 'api') return { text: `DeepSeek · ${health.value.model}`, cls: 'leaf' }
  return { text: '离线规则模式', cls: 'warn' }
})

onMounted(async () => {
  try {
    health.value = await api.health()
  } catch {
    health.value = null
  }
})

function onProfileReady(p) {
  profile.value = p
  tab.value = 'plan'
}

async function generatePlan({ scheme, startDate }) {
  if (!profile.value) {
    tab.value = 'profile'
    return
  }
  planLoading.value = true
  planError.value = ''
  try {
    const p = profile.value
    plan.value = await api.generatePlan({
      user_id: userId.value,
      scheme,
      start_date: startDate,
      request_id: `req-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
      profile: {
        age: Number(p.age),
        gender: p.gender,
        height: Number(p.height),
        weight: Number(p.weight),
        target_weight: Number(p.targetWeight),
        work_type: p.workType,
        allergens: p.allergens,
        disease_tags: p.diseases,
        diet_pref: p.dietPrefs,
        vegetarian: p.dietPrefs.includes('素食'),
      },
    })
  } catch (e) {
    planError.value = e.message
  } finally {
    planLoading.value = false
  }
}
</script>

<template>
  <div class="shell">
    <aside class="rail">
      <div class="brand">
        <div class="brand-mark">
          <span class="brand-dot" />
          <span class="brand-name">柠檬轻断食</span>
        </div>
        <div class="brand-sub">AI Nutritionist Agent</div>
      </div>

      <nav class="nav">
        <button
          v-for="t in TABS"
          :key="t.id"
          class="nav-item"
          :class="{ active: tab === t.id }"
          @click="tab = t.id"
        >
          <span class="idx">{{ t.idx }}</span>
          <span>{{ t.label }}</span>
        </button>
      </nav>

      <div class="rail-foot">
        <div>LLM <b>{{ llmTag.text }}</b></div>
        <div>Session · {{ userId }}</div>
        <div>FastAPI · LangGraph</div>
      </div>
    </aside>

    <main class="main">
      <header class="page-head">
        <div>
          <div class="page-eyebrow">{{ HEAD.eyebrow }}</div>
          <h1 class="page-title">{{ HEAD.title }}</h1>
        </div>
        <p class="page-desc">{{ HEAD.desc }}</p>
      </header>

      <section v-show="tab === 'profile'" class="stagger">
        <ProfileForm @ready="onProfileReady" />
      </section>

      <section v-show="tab === 'plan'" class="stagger">
        <PlanView
          :plan="plan"
          :loading="planLoading"
          :error="planError"
          :profile="profile"
          @generate="generatePlan"
          @go-profile="tab = 'profile'"
        />
      </section>

      <section v-show="tab === 'chat'" class="stagger">
        <ChatPanel :user-id="userId" :profile="profile" />
      </section>

      <section v-show="tab === 'ops'" class="stagger">
        <OpsPanel />
      </section>
    </main>
  </div>
</template>
