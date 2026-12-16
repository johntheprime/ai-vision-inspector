<script setup>
import { ref, computed, onMounted, onUnmounted } from 'vue'

const status = ref({
  total: 0, pass: 0, fail: 0, unknown: 0, pass_rate: 0,
  uptime_s: 0, model_version: 0, camera: '-', inference: '-',
  plc: '-', plc_healthy: false, last_decision: 'NONE', last_sequence: 0
})
const results = ref([])
const connected = ref(false)
const updatedAt = ref('')
let timer = null

async function poll() {
  try {
    const [statusResponse, resultsResponse] = await Promise.all([
      fetch('/api/status'),
      fetch('/api/results?limit=20')
    ])
    status.value = await statusResponse.json()
    results.value = await resultsResponse.json()
    connected.value = true
    updatedAt.value = new Date().toLocaleTimeString('zh-CN', { hour12: false })
  } catch (error) {
    connected.value = false
  }
}

onMounted(() => {
  poll()
  timer = setInterval(poll, 1000)
})
onUnmounted(() => clearInterval(timer))

const passRate = computed(() => (Number(status.value.pass_rate) * 100).toFixed(1))
const uptime = computed(() => {
  const seconds = Number(status.value.uptime_s || 0)
  const hours = Math.floor(seconds / 3600)
  const minutes = Math.floor((seconds % 3600) / 60)
  return `${String(hours).padStart(2, '0')}:${String(minutes).padStart(2, '0')}:${String(seconds % 60).padStart(2, '0')}`
})

function formatTime(timestamp) {
  if (!timestamp) return '-'
  return new Date(Number(timestamp) / 1e6).toLocaleString('zh-CN', { hour12: false })
}

function decisionClass(decision) {
  if (decision === 'PASS') return 'badge pass'
  if (decision === 'FAIL') return 'badge fail'
  return 'badge unknown'
}
</script>

<template>
  <div class="app">
    <header class="topbar">
      <div>
        <h1>产线缺陷检测 · 边缘节点</h1>
        <p class="subtitle">AI 识别系统 / Edge inspection service</p>
      </div>
      <div class="topbar-right">
        <span :class="['connection', connected ? 'online' : 'offline']">
          {{ connected ? '已连接' : '连接断开' }}
        </span>
        <span class="uptime">运行 {{ uptime }}</span>
        <span class="updated">更新 {{ updatedAt || '--:--:--' }}</span>
      </div>
    </header>

    <main>
      <section class="cards">
        <article class="card">
          <span class="label">累计检测</span>
          <strong class="value">{{ status.total }}</strong>
          <span class="hint">units</span>
        </article>
        <article class="card">
          <span class="label">合格</span>
          <strong class="value pass-text">{{ status.pass }}</strong>
          <span class="hint">pass</span>
        </article>
        <article class="card">
          <span class="label">缺陷</span>
          <strong class="value fail-text">{{ status.fail }}</strong>
          <span class="hint">reject</span>
        </article>
        <article class="card">
          <span class="label">未知 / 故障</span>
          <strong class="value unknown-text">{{ status.unknown }}</strong>
          <span class="hint">fail-closed</span>
        </article>
        <article class="card accent">
          <span class="label">合格率</span>
          <strong class="value">{{ passRate }}%</strong>
          <span class="hint">pass rate</span>
        </article>
      </section>

      <section class="panel">
        <div class="panel-head">
          <h2>系统状态</h2>
          <span class="model">模型版本 v{{ status.model_version }}</span>
        </div>
        <div class="health-grid">
          <div class="health-item">
            <span class="label">相机</span>
            <span class="value-text">{{ status.camera }}</span>
          </div>
          <div class="health-item">
            <span class="label">推理后端</span>
            <span class="value-text">{{ status.inference }}</span>
          </div>
          <div class="health-item">
            <span class="label">PLC 通信</span>
            <span :class="['value-text', status.plc_healthy ? 'pass-text' : 'fail-text']">
              {{ status.plc_healthy ? '正常' : '故障' }} · {{ status.plc }}
            </span>
          </div>
          <div class="health-item">
            <span class="label">最近判定</span>
            <span :class="decisionClass(status.last_decision)">{{ status.last_decision }}</span>
          </div>
        </div>
      </section>

      <section class="panel">
        <div class="panel-head">
          <h2>最近检测记录</h2>
          <span class="hint">自动刷新 · 1s</span>
        </div>
        <table>
          <thead>
            <tr>
              <th>序号</th>
              <th>判定</th>
              <th>置信度</th>
              <th>原因</th>
              <th>PLC 回执</th>
              <th>时间</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in results" :key="item.sequence">
              <td class="mono">#{{ item.sequence }}</td>
              <td><span :class="decisionClass(item.decision)">{{ item.decision }}</span></td>
              <td class="mono">{{ Number(item.confidence).toFixed(2) }}</td>
              <td class="reason">{{ item.reason }}</td>
              <td>{{ item.published_to_plc ? '已确认' : '未确认' }}</td>
              <td class="mono">{{ formatTime(item.timestamp_ns) }}</td>
            </tr>
            <tr v-if="results.length === 0">
              <td colspan="6" class="empty">等待首帧图像…</td>
            </tr>
          </tbody>
        </table>
      </section>
    </main>
  </div>
</template>
