<template>
  <section class="page" :data-module="meta.key">
    <header class="page-head">
      <div>
        <h2>{{ meta.name }}</h2>
        <p class="page-desc">{{ meta.desc }}</p>
      </div>
      <div class="page-actions">
        <button class="btn primary" data-testid="open-create" type="button" @click="openCreate">
          登记{{ meta.entity }}
        </button>
        <button class="btn" data-testid="export" type="button" @click="exportRows">
          导出{{ meta.name }}清单
        </button>
      </div>
    </header>

    <div class="stat-row">
      <article v-for="item in stats" :key="item.label" class="stat-card">
        <span class="stat-label">{{ item.label }}</span>
        <strong class="stat-value">{{ item.value }}</strong>
      </article>
    </div>

    <p class="status-legend">
      <span v-for="item in statusSummary" :key="item.status" class="legend-item">
        {{ item.status }}：{{ item.count }}
      </span>
    </p>

    <form class="filter-bar" @submit.prevent="reload">
      <label v-for="field in filterFields" :key="field" class="filter-item">
        <span>{{ field }}</span>
        <input v-model="filters[field]" :data-testid="`filter-${field}`" :placeholder="`按${field}检索`" />
      </label>
      <button class="btn" data-testid="query" type="submit">查询</button>
      <button class="btn ghost" data-testid="reset" type="button" @click="resetFilters">重置条件</button>
    </form>

    <div class="table-scroll"><table class="data-table">
      <thead>
        <tr>
          <th v-for="column in meta.fields" :key="column">{{ column }}</th>
          <th>当前状态</th>
          <th>可执行动作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="row in rows" :key="String(row.id)" :data-testid="`row-${row.id}`" :data-status="String(row.status)">
          <td v-for="column in meta.fields" :key="column">{{ row[column] ?? '—' }}</td>
          <td>{{ row.status }}</td>
          <td class="row-actions">
            <button
              v-for="action in meta.actions"
              :key="action"
              class="link"
              type="button"
              :data-testid="`action-${row.id}-${action}`"
              @click="runAction(action, row)"
            >
              {{ action }}
            </button>
          </td>
        </tr>
        <tr v-if="!rows.length">
          <td :colspan="meta.fields.length + 2" class="empty-state">
            暂无{{ meta.name }}数据，可先登记{{ meta.entity }}
          </td>
        </tr>
      </tbody>
    </table></div>

    <div v-if="showCreate" class="modal-backdrop" data-testid="create-modal">
      <form class="modal" @submit.prevent="submitCreate">
        <h3>登记{{ meta.entity }}</h3>
        <label v-for="field in createFields" :key="field" class="create-field">
          <span>{{ field }}</span>
          <input v-model="createValues[field]" :data-testid="`create-${field}`" :required="createFields.slice(0, 3).includes(field)" />
        </label>
        <div class="page-actions">
          <button class="btn" type="button" @click="showCreate = false">取消</button>
          <button class="btn primary" data-testid="submit-create" type="submit" :disabled="creating">
            {{ creating ? '提交中…' : '确认登记' }}
          </button>
        </div>
      </form>
    </div>

    <footer class="page-foot">
      <span>共 {{ total }} 条{{ meta.name }}记录</span>
      <span v-if="errorMessage" class="error-text">{{ errorMessage }}</span>
    </footer>

    <div v-if="crossLinks.length" class="cross-module">
      <h3>跨模块联动</h3>
      <div class="cross-grid">
        <article v-for="link in crossLinks" :key="link.label" class="cross-card">
          <h4>{{ link.label }}</h4>
          <button class="btn small" data-testid="cross-fetch" type="button" @click="fetchCrossData(link.endpoint)">
            加载数据
          </button>
        </article>
      </div>
      <pre v-if="crossResult" class="cross-result" data-testid="cross-result">{{ formattedResult }}</pre>
    </div>

    <!-- 撤派核验：通知工作台看凭据，农机调度凭凭据核验并办理下一张派工 -->
    <div v-if="verificationPanel" class="cross-module" data-testid="verification-panel">
      <h3>{{ props.moduleKey === 'machine' ? '凭撤派核验凭据办理' : '撤派核验凭据' }}</h3>

      <div class="filter-bar">
        <label class="filter-item">
          <span>撤派核验凭据</span>
          <input v-model="credentialInput" data-testid="credential-input" placeholder="WDR-0001-1" />
        </label>
        <label class="filter-item">
          <span>作业单 id（可选）</span>
          <input v-model="targetTaskInput" data-testid="target-task-input" placeholder="留空则按凭据顺延下一张" />
        </label>
        <button class="btn" data-testid="verify-credential" type="button" @click="verifyCredential">
          核验凭据
        </button>
        <button
          v-if="props.moduleKey === 'machine'"
          class="btn primary"
          data-testid="dispatch-next"
          type="button"
          @click="dispatchNext"
        >
          办理下一张作业单派工
        </button>
      </div>

      <div v-if="oldLinkInputVisible" class="filter-bar">
        <label class="filter-item">
          <span>原联（旧联）</span>
          <input v-model="oldLinkInput" data-testid="old-link-input" placeholder="原登记编号" />
        </label>
        <button class="btn" data-testid="record-old-arrival" type="button" @click="recordOldLink(true)">
          登记此前已到场
        </button>
        <button class="btn" data-testid="record-old-accepted" type="button" @click="recordOldLink(false)">
          登记此前已接单
        </button>
      </div>

      <p v-if="verificationMessage" class="page-foot" data-testid="verification-message">{{ verificationMessage }}</p>
      <pre v-if="verificationResult" class="cross-result" data-testid="verification-result">{{ verificationFormatted }}</pre>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import {
  createEntry,
  downloadEntries,
  listEntries,
  moduleMeta,
  runAction as applyAction,
  CROSS_MODULE_MAP,
} from '@/api/backend-service'
import type { EntryRow } from '@/data/types'

const props = defineProps<{ moduleKey: string }>()
const meta = moduleMeta(props.moduleKey)
const rows = ref<EntryRow[]>([])
const total = ref(0)
const errorMessage = ref('')
const filters = ref<Record<string, string>>({})
const filterFields = meta.fields.slice(0, 3)
const showCreate = ref(false)
const creating = ref(false)
const createValues = ref<Record<string, string>>({})
// 撤派核验凭据、撤回时刻由撤回动作回填，不在登记表单里手填。
const READONLY_FIELDS = ['撤派核验凭据', '撤回时刻']
const createFields = meta.fields.filter((field) => !READONLY_FIELDS.includes(field))
const stats = computed(() => [
  { label: meta.metrics[0], value: total.value },
  { label: meta.metrics[1], value: rows.value.filter((row) => row.status === meta.statuses[1]).length },
  {
    label: meta.metrics[2],
    value: rows.value.filter((row) => row.status === (meta.statuses.includes('已确认') ? '已确认' : meta.statuses[meta.statuses.length - 1])).length,
  },
])
const statusSummary = computed(() =>
  meta.statuses.map((status) => ({
    status,
    count: rows.value.filter((row) => String(row.status) === status).length,
  })),
)

function resetFilters() {
  filters.value = {}
  void reload()
}

async function exportRows() {
  errorMessage.value = ''
  try {
    await downloadEntries(meta.key, filters.value)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '导出失败'
  }
}

function openCreate() {
  createValues.value = Object.fromEntries(createFields.map((field) => [field, '']))
  errorMessage.value = ''
  showCreate.value = true
}

async function submitCreate() {
  creating.value = true
  errorMessage.value = ''
  try {
    const result = await createEntry(meta.key, createValues.value)
    if (!result.ok) throw new Error(result.message)
    showCreate.value = false
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '登记失败'
  } finally {
    creating.value = false
  }
}

async function runAction(action: string, row: EntryRow) {
  errorMessage.value = ''
  try {
    const result = await applyAction(meta.key, Number(row.id), action)
    if (!result.ok) throw new Error(result.message)
    await reload()
  } catch (error) {
    const detail = error instanceof Error ? error.message : '操作失败'
    // 动作被服务端拒绝时也回读一次，页面状态以服务端为准，同时保留拒绝原因。
    await reload()
    errorMessage.value = detail
  }
}

let requestNumber = 0
async function reload() {
  const current = ++requestNumber
  errorMessage.value = ''
  try {
    const payload = await listEntries(meta.key, filters.value)
    if (current !== requestNumber) return
    rows.value = payload.items
    total.value = payload.total
  } catch (error) {
    if (current === requestNumber) errorMessage.value = error instanceof Error ? error.message : '业务列表读取失败'
  }
}

onMounted(reload)

// ---- 跨模块联动 ----
import { request } from '@/api/client'

const crossLinks = CROSS_MODULE_MAP[props.moduleKey] || []
const crossResult = ref<Record<string, unknown> | null>(null)

const formattedResult = computed(() => {
  if (!crossResult.value) return ''
  return JSON.stringify(crossResult.value, null, 2)
})

async function fetchCrossData(endpoint: string) {
  errorMessage.value = ''
  try {
    const id = rows.value.length > 0 ? String(rows.value[0].id) : '1'
    let url = `/api/business/${endpoint}`
    if (!endpoint.includes('dashboard') && !endpoint.includes('freeze') && !endpoint.includes('hold-plan')) {
      url = `${url}/${id}`
    }
    const response = await request(url)
    if (!response.ok) throw new Error('跨模块数据加载失败')
    crossResult.value = await response.json()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '跨模块查询失败'
  }
}

// ---- 撤派核验与派工办理 ----
const verificationPanel = computed(() => ['task', 'machine'].includes(props.moduleKey))
const oldLinkInputVisible = computed(() => props.moduleKey === 'machine')
const credentialInput = ref('')
const targetTaskInput = ref('')
const oldLinkInput = ref('')
const verificationResult = ref<Record<string, unknown> | null>(null)
const verificationMessage = ref('')

const verificationFormatted = computed(() =>
  verificationResult.value ? JSON.stringify(verificationResult.value, null, 2) : '',
)

async function verificationRequest(url: string, init?: RequestInit) {
  verificationMessage.value = ''
  try {
    const response = await request(url, init)
    const payload = await response.json()
    if (!response.ok || payload.ok === false) {
      throw new Error(payload.detail || payload.error || payload.message || '办理未成功')
    }
    verificationResult.value = payload
    verificationMessage.value = payload.message || '办理完成'
    await reload()
  } catch (error) {
    verificationMessage.value = error instanceof Error ? error.message : '办理失败'
  }
}

async function verifyCredential() {
  const credential = credentialInput.value.trim()
  if (!credential) {
    verificationMessage.value = '请先填写撤派核验凭据'
    return
  }
  await verificationRequest(`/api/business/machine-credential/${encodeURIComponent(credential)}`)
}

async function dispatchNext() {
  const credential = credentialInput.value.trim()
  if (!credential) {
    verificationMessage.value = '请先填写撤派核验凭据'
    return
  }
  const taskId = targetTaskInput.value.trim()
  await verificationRequest(`/api/business/machine-dispatch/${encodeURIComponent(credential)}`, {
    method: 'POST',
    body: JSON.stringify({
      task_id: taskId ? Number(taskId) : null,
      request_id: `ui-${Date.now()}`,
    }),
  })
}

async function recordOldLink(arrived: boolean) {
  const link = oldLinkInput.value.trim()
  if (!link) {
    verificationMessage.value = '请先填写原联（旧联）编号'
    return
  }
  await verificationRequest(`/api/business/machine-old-link-fact/${encodeURIComponent(link)}`, {
    method: 'POST',
    body: JSON.stringify({ accepted: true, arrived, reported_at: new Date().toISOString() }),
  })
}
</script>
