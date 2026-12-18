<script setup>
import { ref, computed, onMounted, onUnmounted } from 'vue'

const status = ref({
  total: 0, pass: 0, fail: 0, unknown: 0, pass_rate: 0,
  uptime_s: 0, model_version: 0, camera: '-', inference: '-',
  plc: '-', plc_healthy: false, shadow_mode: false,
  last_decision: 'NONE', last_sequence: 0
})
const results = ref([])
const reviews = ref([])
const reviewStatus = ref('pending')
const reviewTarget = ref(null)
const reviewForm = ref({ disposition: 'PASS', operator: '', reason: '', meaning: 'human disposition' })
const reviewError = ref('')
const reviewBusy = ref(false)
const selected = ref(null)
const connected = ref(false)
const updatedAt = ref('')
let timer = null

async function poll() {
  try {
    const [statusResponse, resultsResponse, reviewResponse] = await Promise.all([
      fetch('/api/status'),
      fetch('/api/results?limit=20'),
      fetch(`/api/review?status=${reviewStatus.value}&limit=50`)
    ])
    status.value = await statusResponse.json()
    results.value = await resultsResponse.json()
    reviews.value = await reviewResponse.json()
    connected.value = true
    updatedAt.value = new Date().toLocaleTimeString('zh-CN', { hour12: false })
  } catch (error) {
    connected.value = false
  }
}

async function loadReviews(status) {
  if (status) reviewStatus.value = status
  try {
    const response = await fetch(`/api/review?status=${reviewStatus.value}&limit=50`)
    reviews.value = await response.json()
  } catch (error) {
    connected.value = false
  }
}

function openReview(item) {
  reviewTarget.value = item
  reviewForm.value = {
    disposition: item.decision === 'PASS' ? 'PASS' : 'FAIL',
    operator: '',
    reason: '',
    meaning: 'human disposition'
  }
  reviewError.value = ''
}

function closeReview() {
  reviewTarget.value = null
  reviewError.value = ''
}

async function submitReview() {
  if (!reviewForm.value.operator.trim() || !reviewForm.value.reason.trim()) {
    reviewError.value = '请填写操作员和复核理由'
    return
  }
  reviewBusy.value = true
  reviewError.value = ''
  try {
    const response = await fetch(`/api/review/${reviewTarget.value.sequence}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(reviewForm.value)
    })
    const data = await response.json()
    if (!response.ok) {
      reviewError.value = data.error || '提交失败'
    } else {
      reviewTarget.value = null
      await poll()
    }
  } catch (error) {
    reviewError.value = '网络错误，未保存复核'
  } finally {
    reviewBusy.value = false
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

function defectTypeLabel(type) {
  const labels = {
    contamination: '污染物',
    flaw: '表面瑕疵',
    anomaly: '异常',
    system: '系统故障'
  }
  return labels[type] || type
}

function showDetail(item) {
  selected.value = item
}

function closeDetail() {
  selected.value = null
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
        <span v-if="status.shadow_mode" class="shadow-badge" title="影子模式：仅判定并记录，不向 PLC 下发剔除">
          影子模式
        </span>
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
          <div class="health-item">
            <span class="label">运行模式</span>
            <span :class="['value-text', status.shadow_mode ? 'unknown-text' : 'pass-text']">
              {{ status.shadow_mode ? '影子模式（不驱动 PLC 剔除）' : '在线控制' }}
            </span>
          </div>
        </div>
      </section>

      <section class="panel">
        <div class="panel-head">
          <div>
            <h2>人工复核队列</h2>
            <span class="hint">影子模式与 UNKNOWN 单元须人工判定并电子签名</span>
          </div>
          <div class="review-tabs">
            <button :class="['tab-button', reviewStatus === 'pending' ? 'active' : '']" @click="loadReviews('pending')">
              待复核 {{ status.review_pending || 0 }}
            </button>
            <button :class="['tab-button', reviewStatus === 'all' ? 'active' : '']" @click="loadReviews('all')">
              全部
            </button>
          </div>
        </div>
        <table>
          <thead>
            <tr>
              <th>序号</th>
              <th>模型判定</th>
              <th>相机</th>
              <th>原因</th>
              <th>状态</th>
              <th>复核结果</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in reviews" :key="`review-${item.sequence}`">
              <td class="mono">#{{ item.sequence }}</td>
              <td><span :class="decisionClass(item.decision)">{{ item.decision }}</span></td>
              <td class="mono">{{ item.camera || '-' }}</td>
              <td class="reason">{{ item.reason }}</td>
              <td>{{ item.status === 'pending' ? '待复核' : '已复核' }}</td>
              <td>
                <template v-if="item.status === 'reviewed'">
                  <span :class="decisionClass(item.disposition)">{{ item.disposition }}</span>
                  <span class="hint"> · {{ item.operator }} · 签名有效 {{ item.signature_valid ? '是' : '否' }}</span>
                </template>
                <span v-else class="hint">—</span>
              </td>
              <td>
                <button v-if="item.status === 'pending'" class="detail-button" @click="openReview(item)">复核</button>
                <span v-else class="hint">{{ item.review_reason }}</span>
              </td>
            </tr>
            <tr v-if="reviews.length === 0">
              <td colspan="7" class="empty">当前没有需要复核的单元</td>
            </tr>
          </tbody>
        </table>
      </section>

      <section class="panel">
        <div class="panel-head">
          <h2>最近检测记录</h2>
          <span class="hint">点击任意行查看缺陷详情 · 自动刷新 1s</span>
        </div>
        <table>
          <thead>
            <tr>
              <th>序号</th>
              <th>判定</th>
              <th>相机</th>
              <th>置信度</th>
              <th>原因</th>
              <th>PLC 回执</th>
              <th>时间</th>
              <th>详情</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in results" :key="item.sequence" class="clickable-row" @click="showDetail(item)">
              <td class="mono">#{{ item.sequence }}</td>
              <td><span :class="decisionClass(item.decision)">{{ item.decision }}</span></td>
              <td class="mono">{{ item.camera || '-' }}</td>
              <td class="mono">{{ Number(item.confidence).toFixed(2) }}</td>
              <td class="reason">{{ item.reason }}</td>
              <td>{{ item.shadow ? '影子（未下发）' : (item.published_to_plc ? '已确认' : '未确认') }}</td>
              <td class="mono">{{ formatTime(item.timestamp_ns) }}</td>
              <td><button class="detail-button" @click.stop="showDetail(item)">查看</button></td>
            </tr>
            <tr v-if="results.length === 0">
              <td colspan="8" class="empty">等待首帧图像…</td>
            </tr>
          </tbody>
        </table>
      </section>
    </main>

    <div v-if="reviewTarget" class="drawer-backdrop" @click.self="closeReview">
      <aside class="drawer review-drawer">
        <header class="drawer-head">
          <div>
            <h2>人工复核 #{{ reviewTarget.sequence }}</h2>
            <span class="hint">模型判定 {{ reviewTarget.decision }} · {{ reviewTarget.reason }}</span>
          </div>
          <button class="close-button" aria-label="关闭" @click="closeReview">×</button>
        </header>
        <div class="review-form">
          <label class="field">
            <span class="label">实际处置判定</span>
            <select v-model="reviewForm.disposition">
              <option value="PASS">PASS · 放行</option>
              <option value="FAIL">FAIL · 拦截/剔除</option>
            </select>
          </label>
          <label class="field">
            <span class="label">操作员（电子签名主体）</span>
            <input v-model="reviewForm.operator" type="text" placeholder="例如 alice" autocomplete="off" />
          </label>
          <label class="field">
            <span class="label">复核理由</span>
            <textarea v-model="reviewForm.reason" rows="3" placeholder="描述复核依据，例如复检未见污染物"></textarea>
          </label>
          <label class="field">
            <span class="label">签名含义</span>
            <input v-model="reviewForm.meaning" type="text" />
          </label>
          <p v-if="reviewError" class="review-error">{{ reviewError }}</p>
          <div class="review-actions">
            <button class="detail-button" @click="closeReview">取消</button>
            <button class="primary-button" :disabled="reviewBusy" @click="submitReview">
              {{ reviewBusy ? '提交中…' : '电子签名并提交' }}
            </button>
          </div>
          <p class="hint">提交后处置不可修改；签名绑定序号、处置、操作员、理由、含义与时间戳。</p>
        </div>
      </aside>
    </div>

    <div v-if="selected" class="drawer-backdrop" @click.self="closeDetail">
      <aside class="drawer">
        <header class="drawer-head">
          <div>
            <h2>判定详情 #{{ selected.sequence }}</h2>
            <span class="hint">{{ formatTime(selected.timestamp_ns) }}</span>
          </div>
          <button class="close-button" aria-label="关闭" @click="closeDetail">×</button>
        </header>

        <div class="detail-summary">
          <div class="detail-row">
            <span class="label">判定结果</span>
            <span :class="decisionClass(selected.decision)">{{ selected.decision }}</span>
          </div>
          <div class="detail-row">
            <span class="label">来源相机</span>
            <strong class="mono">{{ selected.camera || '-' }}</strong>
          </div>
          <div class="detail-row">
            <span class="label">判定原因</span>
            <span class="detail-reason">{{ selected.reason }}</span>
          </div>
          <div class="detail-row">
            <span class="label">置信度 / 模型</span>
            <span class="mono">{{ Number(selected.confidence).toFixed(3) }} · v{{ selected.model_version }}</span>
          </div>
          <div class="detail-row">
            <span class="label">PLC 回执</span>
            <span v-if="selected.shadow">影子模式，未下发 PLC</span>
            <span v-else>{{ selected.published_to_plc ? '已确认' : '未确认' }}</span>
          </div>
          <div v-if="selected.shadow" class="detail-row">
            <span class="label">运行模式</span>
            <span class="unknown-text">影子模式 · 待人工判定</span>
          </div>
        </div>

        <h3 class="detail-title">缺陷明细</h3>
        <div v-if="selected.defects && selected.defects.length" class="defect-list">
          <article v-for="(defect, index) in selected.defects" :key="index" class="defect-item">
            <div class="defect-head">
              <span class="defect-type">{{ defectTypeLabel(defect.type) }}</span>
              <span class="mono">{{ Number(defect.score).toFixed(3) }} / {{ Number(defect.threshold).toFixed(3) }}</span>
            </div>
            <p class="defect-reason">{{ defect.reason }}</p>
            <p class="hint">图块 #{{ defect.tile_index }} · 矩形 [{{ defect.tile_rect.join(', ') }}]</p>
          </article>
        </div>
        <p v-else class="empty">无缺陷明细（PASS 或记录尚未生成明细）</p>
      </aside>
    </div>
  </div>
</template>
