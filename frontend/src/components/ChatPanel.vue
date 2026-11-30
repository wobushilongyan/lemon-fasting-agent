<script setup>
import { ref, nextTick, computed } from 'vue'
import { api } from '../api.js'

const props = defineProps({
  userId: { type: String, required: true },
  profile: { type: Object, default: null },
})

const sessionId = 's-' + Math.random().toString(36).slice(2, 9)
const messages = ref([
  {
    role: 'assistant',
    text: '你好，我是你的断食私教。断食期间能喝什么、怎么安排夜班作息、身体不适怎么处理，都可以问我。涉及孕期、用药、慢性病的问题我会转给专业营养师。',
    sources: [],
    notice: '',
  },
])
const input = ref('')
const sending = ref(false)
const error = ref('')
const scroller = ref(null)

const PRESETS = [
  '16:8 期间能不能喝奶茶',
  '夜班能不能吃宵夜',
  '断食期间可以运动吗',
  '18:6 和 16:8 有什么区别',
  '断食时头晕怎么办',
  '我怀孕了能做 16:8 吗',
  '我在吃二甲双胍，断食要注意什么',
]

const stageLabel = {
  load_memory: '加载记忆',
  guard_in: '入口护栏',
  handoff: '转人工',
  rewrite_query: '查询改写',
  retrieve: '混合检索',
  generate: '生成回答',
  generate_fallback: '生成·兜底',
  generate_extractive: '生成·摘录',
  generate_no_source: '无依据',
  guard_out: '出口复核',
  save_memory: '记忆落库',
}

const lastStages = ref([])
const hasHighRiskPreset = computed(() => PRESETS.filter((p) => p.includes('怀孕') || p.includes('二甲双胍')).length > 0)

async function send(text) {
  const q = (text ?? input.value).trim()
  if (!q || sending.value) return
  input.value = ''
  error.value = ''
  messages.value.push({ role: 'user', text: q })
  sending.value = true
  scrollDown()
  try {
    const res = await api.ask({
      session_id: sessionId,
      user_id: props.userId,
      question: q,
      stream: false,
    })
    lastStages.value = res.stages || []
    messages.value.push({
      role: res.handoff ? 'handoff' : 'assistant',
      text: res.answer,
      sources: res.sources || [],
      notice: res.notice || '',
      ticketId: res.ticket_id,
      rewritten: res.rewritten_query,
      original: q,
      risk: res.risk_level,
    })
  } catch (e) {
    error.value = e.message
  } finally {
    sending.value = false
    scrollDown()
  }
}

function scrollDown() {
  nextTick(() => {
    if (scroller.value) scroller.value.scrollTop = scroller.value.scrollHeight
  })
}

function onKey(e) {
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault()
    send()
  }
}
</script>

<template>
  <div class="chat-layout">
    <div class="card chat-card">
      <div class="chat-head">
        <div>
          <span class="panel-label">/api/v1/chat/ask</span>
          <div class="chat-title">AI 私教对话</div>
        </div>
        <span class="tag leaf">session {{ sessionId }}</span>
      </div>

      <div ref="scroller" class="messages">
        <div
          v-for="(m, i) in messages"
          :key="i"
          class="msg"
          :class="m.role === 'user' ? 'me' : m.role === 'handoff' ? 'handoff' : 'coach'"
        >
          <div class="bubble">
            <p class="bubble-text">{{ m.text }}</p>

            <div v-if="m.handoff || m.role === 'handoff'" class="ticket">
              <span class="tag warn">已转人工</span>
              <span class="ticket-id">工单 {{ m.ticketId }}</span>
            </div>

            <div v-if="m.sources && m.sources.length" class="src-row">
              <span class="src-label">引用</span>
              <span v-for="s in m.sources" :key="s.parent_id" class="tag">{{ s.title }}</span>
            </div>

            <p v-if="m.notice" class="notice">{{ m.notice }}</p>

            <p v-if="m.rewritten && m.rewritten !== m.original" class="rewrite">
              改写后查询：{{ m.rewritten }}
            </p>
          </div>
        </div>

        <div v-if="sending" class="msg coach">
          <div class="bubble typing">
            <span /><span /><span />
          </div>
        </div>
      </div>

      <div class="composer">
        <textarea
          v-model="input"
          class="composer-input"
          rows="2"
          maxlength="300"
          placeholder="问点具体的，比如「16:8 期间能不能喝奶茶」"
          @keydown="onKey"
        />
        <button class="btn" :disabled="sending || !input.trim()" @click="send()">
          {{ sending ? '思考中' : '发送' }}
        </button>
      </div>
      <p v-if="error" class="inline-error">{{ error }}</p>
    </div>

    <aside class="chat-side">
      <div class="card preset-card">
        <span class="panel-label">试一试 · 含风险分支</span>
        <button v-for="p in PRESETS" :key="p" class="preset" @click="send(p)">
          {{ p }}
          <span v-if="p.includes('怀孕') || p.includes('二甲双胍')" class="dot-risk" />
        </button>
        <p v-if="hasHighRiskPreset" class="preset-note">带红点的会被入口护栏拦下并转人工——这是刻意做的「不漏判」验证。</p>
      </div>

      <div class="card stage-card">
        <span class="panel-label">本轮经过的节点</span>
        <div class="stage-list">
          <span
            v-for="(s, i) in lastStages"
            :key="i"
            class="stage"
            :class="{ risk: s === 'handoff', fallback: s.includes('fallback') || s.includes('extractive') }"
          >{{ stageLabel[s.split(':')[0]] || s }}</span>
          <span v-if="!lastStages.length" class="stage dim">发送一条问题后显示</span>
        </div>
        <p class="stage-note">
          高危问题在 <b>handoff</b> 处短路，不会再走检索与生成——省下模型调用，也避免越界。
        </p>
      </div>
    </aside>
  </div>
</template>

<style scoped>
.chat-layout {
  display: grid;
  grid-template-columns: minmax(0, 1.7fr) minmax(0, 1fr);
  gap: 24px;
  align-items: start;
}

.chat-card {
  display: flex;
  flex-direction: column;
  height: min(680px, calc(100vh - 220px));
  min-height: 480px;
}

.chat-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  padding: 20px 24px 16px;
  border-bottom: 1px solid var(--ink);
}

.chat-title {
  font-family: var(--f-display);
  font-size: 21px;
  margin-top: 4px;
}

.messages {
  flex: 1;
  overflow-y: auto;
  padding: 22px 24px;
  display: flex;
  flex-direction: column;
  gap: 18px;
  scroll-behavior: smooth;
}

.msg {
  display: flex;
  animation: rise 0.35s cubic-bezier(0.22, 0.8, 0.3, 1) both;
}

.msg.me {
  justify-content: flex-end;
}

.bubble {
  max-width: 84%;
  padding: 12px 16px;
  border-radius: var(--radius);
  border: 1px solid var(--line);
  background: var(--paper);
}

.msg.me .bubble {
  background: var(--ink);
  border-color: var(--ink);
  color: var(--paper-2);
}

.msg.handoff .bubble {
  background: rgba(168, 68, 42, 0.07);
  border-color: var(--clay);
}

.bubble-text {
  margin: 0;
  white-space: pre-wrap;
  line-height: 1.75;
  font-size: 13.5px;
}

.msg.me .bubble-text {
  font-family: var(--f-body);
}

.src-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin-top: 12px;
  padding-top: 10px;
  border-top: 1px dashed var(--line);
}

.src-label {
  font-family: var(--f-mono);
  font-size: 9.5px;
  letter-spacing: 0.14em;
  color: var(--ink-faint);
  text-transform: uppercase;
}

.notice {
  margin: 10px 0 0;
  font-size: 11.5px;
  color: var(--ink-faint);
  line-height: 1.6;
}

.rewrite {
  margin: 8px 0 0;
  font-family: var(--f-mono);
  font-size: 10.5px;
  color: var(--leaf);
}

.ticket {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 12px;
  padding-top: 10px;
  border-top: 1px dashed rgba(168, 68, 42, 0.35);
}

.ticket-id {
  font-family: var(--f-mono);
  font-size: 10.5px;
  color: var(--clay);
}

.typing {
  display: flex;
  gap: 5px;
  align-items: center;
  padding: 16px 18px;
}

.typing span {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--leaf);
  animation: blink 1s infinite;
}

.typing span:nth-child(2) {
  animation-delay: 0.15s;
}

.typing span:nth-child(3) {
  animation-delay: 0.3s;
}

.composer {
  display: flex;
  gap: 12px;
  align-items: flex-end;
  padding: 16px 20px;
  border-top: 1px solid var(--ink);
  background: var(--paper-2);
}

.composer-input {
  flex: 1;
  resize: none;
  background: var(--paper);
  border: 1px solid var(--line-strong);
  border-radius: var(--radius);
  padding: 10px 12px;
  line-height: 1.6;
  font-size: 13.5px;
  transition: border-color 0.2s, background 0.2s;
}

.composer-input:focus {
  outline: none;
  border-color: var(--ink);
  background: #fff;
}

.inline-error {
  margin: 0;
  padding: 8px 20px 14px;
  font-size: 12px;
  color: var(--clay);
}

.chat-side {
  display: grid;
  gap: 20px;
}

.preset-card,
.stage-card {
  padding: 22px 24px;
}

.preset {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  width: 100%;
  text-align: left;
  background: none;
  border: none;
  border-bottom: 1px dashed var(--line);
  padding: 10px 0;
  font-size: 12.5px;
  color: var(--ink-soft);
  transition: color 0.18s, padding-left 0.18s;
}

.preset:hover {
  color: var(--ink);
  padding-left: 6px;
}

.preset:last-of-type {
  border-bottom: none;
}

.dot-risk {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--clay);
  flex: none;
}

.preset-note {
  margin: 10px 0 0;
  padding-top: 12px;
  border-top: 1px solid var(--line);
  font-size: 11px;
  color: var(--ink-faint);
  line-height: 1.7;
}

.stage-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 14px;
}

.stage {
  font-family: var(--f-mono);
  font-size: 10px;
  padding: 4px 9px;
  border: 1px solid var(--line-strong);
  color: var(--ink-soft);
  background: var(--paper);
  animation: rise 0.3s both;
}

.stage.risk {
  border-color: var(--clay);
  color: var(--clay);
}

.stage.fallback {
  border-color: var(--lemon-deep);
  color: var(--lemon-deep);
}

.stage.dim {
  border-style: dashed;
  color: var(--ink-faint);
}

.stage-note {
  margin: 16px 0 0;
  padding-top: 12px;
  border-top: 1px dashed var(--line);
  font-size: 11px;
  color: var(--ink-faint);
  line-height: 1.7;
}

.stage-note b {
  color: var(--clay);
  font-weight: 500;
}

@media (max-width: 1000px) {
  .chat-layout {
    grid-template-columns: 1fr;
  }
  .chat-card {
    height: 560px;
  }
}
</style>
