<script setup>
import { reactive, computed } from 'vue'
import { ALLERGENS, DIET_PREFS, DISEASES, WORK_TYPES } from '../api.js'

const emit = defineEmits(['ready'])

const form = reactive({
  gender: 'female',
  age: 28,
  height: 168,
  weight: 72,
  targetWeight: 63,
  workType: 'night_shift',
  allergens: ['海鲜'],
  dietPrefs: ['不吃辣'],
  diseases: [],
})

function toggle(list, item) {
  const i = list.indexOf(item)
  if (i >= 0) list.splice(i, 1)
  else list.push(item)
}

const bmrPreview = computed(() => {
  const s = form.gender === 'male' ? 5 : -161
  const v = 10 * form.weight + 6.25 * form.height - 5 * form.age + s
  return Math.round(v)
})

const tdeePreview = computed(() => {
  const act = ['day_shift', 'rotating'].includes(form.workType) ? 1.5 : 1.4
  return Math.round(bmrPreview.value * act)
})

const valid = computed(
  () => form.height > 100 && form.weight > 30 && form.targetWeight < form.weight && form.targetWeight > 30,
)

const constraintPreview = computed(() => {
  const notes = []
  if (form.allergens.length) notes.push(`排除过敏食材：${form.allergens.join('、')}`)
  form.dietPrefs.forEach((p) => {
    if (p === '素食') notes.push('素食 → 剔除全部肉/海鲜/内脏')
    else notes.push(`${p} → 对应标签硬过滤`)
  })
  if (form.diseases.length) notes.push(`慢性病限制：${form.diseases.join('、')}`)
  const shift = { day_shift: 0, night_shift: 8, rotating: 2, free: 1 }[form.workType]
  notes.push(`进食窗口整体平移 ${shift} 小时，匹配${WORK_TYPES.find((w) => w.id === form.workType)?.label}作息`)
  return notes
})

function submit() {
  if (!valid.value) return
  emit('ready', {
    ...form,
    targetWeight: Number(form.targetWeight),
  })
}
</script>

<template>
  <div class="grid-2">
    <form class="card form-card" @submit.prevent="submit">
      <div class="card-head">
        <span class="panel-label">lemon_user_profile</span>
        <h2 class="card-title">身体基础</h2>
      </div>

      <div class="row-3">
        <div class="field">
          <label>性别</label>
          <div class="seg">
            <button
              type="button"
              :class="{ on: form.gender === 'female' }"
              @click="form.gender = 'female'"
            >女</button>
            <button type="button" :class="{ on: form.gender === 'male' }" @click="form.gender = 'male'">
              男
            </button>
          </div>
        </div>
        <div class="field">
          <label>年龄</label>
          <input v-model.number="form.age" class="input" type="number" min="14" max="80" />
        </div>
        <div class="field">
          <label>身高 cm</label>
          <input v-model.number="form.height" class="input" type="number" step="0.5" />
        </div>
        <div class="field">
          <label>体重 kg</label>
          <input v-model.number="form.weight" class="input" type="number" step="0.5" />
        </div>
        <div class="field">
          <label>目标体重 kg</label>
          <input v-model.number="form.targetWeight" class="input" type="number" step="0.5" />
        </div>
        <div class="field">
          <label>作息类型</label>
          <select v-model="form.workType" class="select">
            <option v-for="w in WORK_TYPES" :key="w.id" :value="w.id">{{ w.label }}</option>
          </select>
        </div>
      </div>

      <div class="card-head sub">
        <h3 class="card-title sm">过敏原</h3>
        <span class="hint">命中即从食谱池硬过滤，模型根本看不到</span>
      </div>
      <div class="chip-row">
        <button
          v-for="a in ALLERGENS"
          :key="a"
          type="button"
          class="tag"
          :class="{ on: form.allergens.includes(a) }"
          @click="toggle(form.allergens, a)"
        >{{ a }}</button>
      </div>

      <div class="card-head sub">
        <h3 class="card-title sm">饮食偏好 / 忌口</h3>
      </div>
      <div class="chip-row">
        <button
          v-for="d in DIET_PREFS"
          :key="d"
          type="button"
          class="tag"
          :class="{ on: form.dietPrefs.includes(d) }"
          @click="toggle(form.dietPrefs, d)"
        >{{ d }}</button>
      </div>

      <div class="card-head sub">
        <h3 class="card-title sm">慢性病</h3>
        <span class="hint">仅用于叠加饮食限制，真正的健康判断走转人工</span>
      </div>
      <div class="chip-row">
        <button
          v-for="d in DISEASES"
          :key="d"
          type="button"
          class="tag"
          :class="{ on: form.diseases.includes(d) }"
          @click="toggle(form.diseases, d)"
        >{{ d }}</button>
      </div>

      <div class="form-foot">
        <p v-if="!valid" class="warn-text">请检查：身高 &gt; 100，体重 &gt; 30，目标体重需小于当前体重。</p>
        <button class="btn" type="submit" :disabled="!valid">完成建档 → 选方案</button>
      </div>
    </form>

    <aside class="side">
      <div class="card meter-card">
        <span class="panel-label">Mifflin-St Jeor</span>
        <div class="meter-num">{{ bmrPreview }}<small>kcal 基础代谢</small></div>
        <div class="meter-num dim">{{ tdeePreview }}<small>kcal 日消耗</small></div>
        <div class="meter-note">
          目标体重差 <b>{{ (form.weight - form.targetWeight).toFixed(1) }} kg</b>，
          按每周减 0.5kg 约需 <b>{{ Math.max(1, Math.ceil(((form.weight - form.targetWeight) / 0.5))) }}</b> 周。
        </div>
      </div>

      <div class="card constraint-card">
        <span class="panel-label">将写入 build_constraint</span>
        <ul class="constraint-list">
          <li v-for="(n, i) in constraintPreview" :key="i">
            <span class="num">{{ String(i + 1).padStart(2, '0') }}</span>{{ n }}
          </li>
        </ul>
        <p class="footnote">这些约束全部在调模型之前生效——这与「靠提示词让模型别选错」是两回事。</p>
      </div>
    </aside>
  </div>
</template>

<style scoped>
.grid-2 {
  display: grid;
  grid-template-columns: minmax(0, 1.55fr) minmax(0, 1fr);
  gap: 26px;
  align-items: start;
}

.form-card {
  padding: 26px 28px 24px;
}

.card-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 16px;
}

.card-head.sub {
  margin: 26px 0 10px;
  padding-top: 18px;
  border-top: 1px dashed var(--line);
}

.card-title {
  font-size: 22px;
}

.card-title.sm {
  font-size: 15px;
  font-family: var(--f-body);
  font-weight: 700;
}

.hint {
  font-size: 11.5px;
  color: var(--ink-faint);
}

.row-3 {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 18px 20px;
}

.seg {
  display: flex;
  border-bottom: 1px solid var(--line-strong);
}

.seg button {
  flex: 1;
  background: none;
  border: none;
  padding: 8px 0;
  color: var(--ink-faint);
  transition: color 0.18s, background 0.18s;
}

.seg button.on {
  background: var(--ink);
  color: var(--lemon);
}

.chip-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.chip-row .tag {
  transition: transform 0.16s, background 0.16s, color 0.16s, border-color 0.16s;
}

.chip-row .tag:hover {
  transform: translateY(-1px);
  border-color: var(--ink);
}

.form-foot {
  margin-top: 30px;
  padding-top: 20px;
  border-top: 1px solid var(--ink);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
}

.warn-text {
  margin: 0;
  font-size: 12px;
  color: var(--clay);
}

.side {
  display: grid;
  gap: 20px;
}

.meter-card {
  padding: 24px 26px;
  background: linear-gradient(160deg, var(--ink) 0%, #24352a 100%);
  color: var(--paper-2);
  border-color: var(--ink);
}

.meter-card .panel-label {
  color: var(--lemon);
}

.meter-num {
  font-family: var(--f-display);
  font-size: 44px;
  font-weight: 300;
  line-height: 1.1;
  margin-top: 10px;
  letter-spacing: -0.02em;
}

.meter-num small {
  font-family: var(--f-mono);
  font-size: 10.5px;
  letter-spacing: 0.12em;
  color: var(--leaf-light);
  margin-left: 10px;
}

.meter-num.dim {
  font-size: 26px;
  color: #cfd8cd;
  margin-top: 4px;
}

.meter-note {
  margin-top: 18px;
  padding-top: 14px;
  border-top: 1px solid rgba(246, 241, 228, 0.18);
  font-size: 12.5px;
  color: #c8d2c6;
}

.meter-note b {
  color: var(--lemon);
  font-weight: 500;
}

.constraint-card {
  padding: 24px 26px;
}

.constraint-list {
  list-style: none;
  margin: 14px 0 0;
  padding: 0;
  display: grid;
  gap: 10px;
}

.constraint-list li {
  display: grid;
  grid-template-columns: 26px 1fr;
  gap: 6px;
  font-size: 12.5px;
  color: var(--ink-soft);
  line-height: 1.6;
}

.constraint-list .num {
  font-family: var(--f-mono);
  font-size: 10px;
  color: var(--lemon-deep);
  padding-top: 3px;
}

.footnote {
  margin: 18px 0 0;
  padding-top: 14px;
  border-top: 1px dashed var(--line);
  font-size: 11.5px;
  color: var(--ink-faint);
  line-height: 1.7;
}

@media (max-width: 980px) {
  .grid-2,
  .row-3 {
    grid-template-columns: 1fr;
  }
}
</style>
