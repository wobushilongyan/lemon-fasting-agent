/** 统一 API 封装：错误统一抛出，由页面决定如何展示。 */
const BASE = ''

async function request(path, options = {}) {
  const res = await fetch(BASE + path, {
    headers: { 'Content-Type': 'application/json' },
    ...options,
  })
  const text = await res.text()
  let data
  try {
    data = text ? JSON.parse(text) : null
  } catch {
    throw new Error(`响应不是合法 JSON（${res.status}）`)
  }
  if (!res.ok) {
    const detail = data?.detail
    throw new Error(typeof detail === 'string' ? detail : `请求失败（${res.status}）`)
  }
  return data
}

export const api = {
  health: () => request('/api/health'),
  generatePlan: (payload) =>
    request('/api/v1/plan/generate', { method: 'POST', body: JSON.stringify(payload) }),
  ask: (payload) => request('/api/v1/chat/ask', { method: 'POST', body: JSON.stringify(payload) }),
  adminStats: () => request('/api/v1/admin/stats'),
  tickets: () => request('/api/v1/admin/tickets'),
  recipes: () => request('/api/v1/admin/recipes'),
  safetyRules: () => request('/api/v1/admin/safety-rules'),
}

export const MEAL_LABEL = { 1: '早餐', 2: '午餐', 3: '晚餐' }
export const SCHEMES = [
  { id: '16:8', label: '16:8', desc: '16 小时断食 / 8 小时进食', level: '入门首选' },
  { id: '18:6', label: '18:6', desc: '18 小时断食 / 6 小时进食', level: '进阶' },
  { id: '5:2', label: '5:2', desc: '一周五天正常，两天低热量', level: '间歇' },
  { id: 'starter', label: '10:14', desc: '10 小时进食 / 14 小时断食', level: '最温和' },
]
export const WORK_TYPES = [
  { id: 'day_shift', label: '白班' },
  { id: 'night_shift', label: '夜班' },
  { id: 'rotating', label: '轮班' },
  { id: 'free', label: '时间自由' },
]
export const ALLERGENS = ['海鲜', '花生', '蛋', '牛奶', '大豆', '麸质']
export const DIET_PREFS = ['不吃辣', '不吃内脏', '素食']
export const DISEASES = ['高血压', '痛风', '高血脂']
