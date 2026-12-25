<template>
  <div>
    <div class="topbar">
      <div>
        <div class="brand">{{ project.name || "项目" }}</div>
        <div class="muted">当前模型：{{ project.model?.model_name || "未配置" }} · 来源 {{ project.model?.source || "-" }}</div>
      </div>
      <div class="row">
        <el-button @click="$router.push('/models')">模型配置</el-button>
        <el-button @click="$router.push('/')">项目列表</el-button>
      </div>
    </div>
    <div class="page" :class="{ wide: tab === 'req' }">
      <el-tabs v-model="tab">
        <el-tab-pane label="仓库与索引" name="repo">
          <div class="card">
            <el-form label-width="90px">
              <el-form-item label="名称"><el-input v-model="repoForm.name" /></el-form-item>
              <el-form-item label="地址"><el-input v-model="repoForm.url" placeholder="Git 地址或本地仓库路径" /></el-form-item>
              <el-form-item label="凭证类型">
                <el-select v-model="repoForm.auth_type" style="width: 180px">
                  <el-option label="Token" value="token" />
                  <el-option label="用户名密码" value="password" />
                </el-select>
              </el-form-item>
              <el-form-item label="用户名"><el-input v-model="repoForm.username" /></el-form-item>
              <el-form-item label="凭证"><el-input v-model="repoForm.secret" type="password" show-password /></el-form-item>
              <el-button type="primary" @click="addRepo">登记仓库</el-button>
            </el-form>
          </div>
          <div class="card">
            <el-table :data="repos">
              <el-table-column prop="name" label="仓库" />
              <el-table-column prop="url" label="地址" />
              <el-table-column prop="last_status" label="状态" width="110" />
              <el-table-column label="失败原因" min-width="280">
                <template #default="{ row }">
                  <span v-if="row.last_error && row.last_status === '已索引'" class="muted">{{ row.last_error }}</span>
                  <span v-else-if="row.last_error" class="fail-reason">{{ row.last_error }}</span>
                  <span v-else class="muted">-</span>
                </template>
              </el-table-column>
              <el-table-column label="凭证" width="90">
                <template #default="{ row }">{{ row.secret_configured ? "已配置" : "未配置" }}</template>
              </el-table-column>
              <el-table-column label="操作" width="220">
                <template #default="{ row }">
                  <el-button size="small" @click="openEdit(row)">修改</el-button>
                  <el-button size="small" @click="indexRepo(row)">重新索引</el-button>
                </template>
              </el-table-column>
            </el-table>
          </div>
        </el-tab-pane>

        <el-tab-pane label="模块画像" name="module">
          <div class="card row">
            <el-select v-model="moduleFilter" clearable placeholder="分类" style="width: 140px" @change="loadModules">
              <el-option label="核心" value="核心" />
              <el-option label="重要" value="重要" />
              <el-option label="一般" value="一般" />
            </el-select>
            <el-checkbox v-model="focusOnly" @change="loadModules">只看重点模块</el-checkbox>
          </div>
          <div class="card" v-for="m in modules" :key="m.id">
            <div class="row" style="justify-content: space-between">
              <strong>{{ m.name }}</strong>
              <span>{{ m.category }} · 热度 {{ m.heat_90d }} · 入口 {{ m.entry_count }}</span>
            </div>
            <p>{{ m.responsibility }}</p>
            <div class="row">
              <el-button v-for="p in m.evidence_paths" :key="p" size="small" @click="openFile(p)">{{ p }}</el-button>
            </div>
            <div class="row" style="margin-top: 8px">
              <el-select v-model="m.category" style="width: 120px">
                <el-option label="核心" value="核心" /><el-option label="重要" value="重要" /><el-option label="一般" value="一般" />
              </el-select>
              <el-checkbox v-model="m.focus">重点模块</el-checkbox>
              <el-button size="small" @click="saveModule(m)">保存纠正</el-button>
            </div>
          </div>
        </el-tab-pane>

        <el-tab-pane label="启动依赖" name="dep">
          <div class="card">
            <p>共 {{ depGroups.length }} 类启动依赖。点开后查看各环境连接信息。</p>
          </div>
          <el-collapse v-model="openedDeps">
            <el-collapse-item v-for="group in depGroups" :key="group.kind" :name="group.kind">
              <template #title>
                <strong>{{ group.label }}</strong>
                <span class="muted dep-count">{{ group.items.length }} 个环境</span>
              </template>
              <div class="dep-env" v-for="d in group.items" :key="d.id">
                <strong>{{ d.service || "未标注服务" }}</strong>
                · {{ d.profile || "未标注环境" }}
                · {{ d.required === false ? "启动可选" : "启动需要" }}
                · 证据
                <el-button link @click="openFile(d.evidence_path)">{{ d.evidence_path }}</el-button>
                <div class="row" style="margin-top: 8px">
                  <el-input v-model="d.host" placeholder="主机" style="width: 160px" />
                  <el-input v-model="d.port" placeholder="端口" style="width: 100px" />
                  <el-input v-model="d.database" placeholder="库名" style="width: 140px" />
                  <el-input v-model="d.username" placeholder="用户名" style="width: 140px" />
                  <el-input v-model="d.password" type="password" placeholder="密码，测试时填写" style="width: 180px" show-password />
                  <el-button type="primary" :disabled="!d.host || !d.port || String(d.host).startsWith('${')" @click="testDep(d)">测试连接</el-button>
                </div>
                <p class="muted">缺失：{{ (d.missing || []).join("、") || "无" }}；密码 {{ d.password_masked || "未解析到" }}</p>
                <p v-if="d.last_test">最近结果：{{ d.last_test }} {{ d.last_test_detail }}</p>
              </div>
            </el-collapse-item>
          </el-collapse>
        </el-tab-pane>

        <el-tab-pane label="第三方接口" name="api">
          <div class="card">
            <p>共 {{ apiGroups.length }} 类第三方接口。这里列出的是外部系统提供给本项目调用的接口，点开后查看具体地址。</p>
          </div>
          <el-collapse v-model="openedApis">
            <el-collapse-item v-for="group in apiGroups" :key="group.name" :name="group.name">
              <template #title>
                <strong>{{ group.name }}</strong>
                <span class="muted dep-count">{{ group.items.length }} 个接口</span>
              </template>
              <div class="dep-env" v-for="a in group.items" :key="a.id">
                <strong>{{ a.core_feature || "外部接口" }}</strong>
                <p>{{ a.url || "地址待确认" }}</p>
                <p>入参示例</p>
                <pre class="example">{{ a.request_example || "待确认" }}</pre>
                <p>出参示例</p>
                <pre class="example">{{ a.response_example || "待确认" }}</pre>
              </div>
            </el-collapse-item>
          </el-collapse>
        </el-tab-pane>

        <el-tab-pane label="需求工作台" name="req">
          <div class="card">
            <el-input v-model="reqForm.title" placeholder="需求标题" style="margin-bottom: 8px" />
            <el-input v-model="reqForm.description" type="textarea" :rows="4" placeholder="需求描述" />
            <el-input v-model="reqForm.constraints" placeholder="约束：工期、禁改范围、角色" style="margin-top: 8px" />
            <el-upload
              style="margin-top: 8px"
              drag
              multiple
              :auto-upload="false"
              :limit="8"
              accept=".png,.jpg,.jpeg,.webp,.gif,.txt,.md,.json,.csv,.docx"
              :file-list="reqFiles"
              :on-change="onReqFile"
              :on-remove="onReqFileRemove"
              :on-exceed="() => ElMessage.warning('每个需求最多 8 个附件')"
            >
              <div>把截图或说明文件拖到这里，或点击选择</div>
              <template #tip>
                <div class="muted">支持图片、文本和 Word。分析时会结合附件文字和需求描述定位源码。</div>
              </template>
            </el-upload>
            <el-button type="primary" style="margin-top: 8px" :loading="reqSaving" @click="createReq">开始分析</el-button>
          </div>
          <div class="card">
            <el-table :data="requirements" @row-click="openReq">
              <el-table-column prop="title" label="需求" />
              <el-table-column prop="status" label="状态" />
              <el-table-column prop="attachment_count" label="附件" width="80" />
              <el-table-column prop="model_name" label="模型" />
              <el-table-column prop="model_source" label="来源" />
            </el-table>
          </div>
          <div class="req-board" v-if="currentReq">
            <div class="card req-main">
              <div class="req-head">
                <div>
                  <h3>{{ currentReq.title }}</h3>
                  <div class="req-meta">
                    <span class="status-pill">{{ currentReq.status }}</span>
                    <span v-if="currentReq.open" class="muted">仍有待确认项，不能冻结。</span>
                    <span v-if="currentReq.stale_steps?.length" class="muted">待重算：{{ currentReq.stale_steps.join("、") }}</span>
                  </div>
                </div>
                <div class="row">
                  <el-button :loading="reqSaving" @click="reanalyzeReq">重新分析</el-button>
                  <el-button type="primary" :disabled="currentReq.open" @click="freezeReq">冻结</el-button>
                </div>
              </div>
              <p class="req-desc">{{ currentReq.description }}</p>
              <p v-if="!hasDesign" class="muted">当前还是旧版分析结果，请点重新分析，生成精简方案。</p>
              <template v-if="hasDesign">
                <section class="req-section">
                  <h4>分析</h4>
                  <p class="summary-text">{{ design.summary || currentReq.analysis?.summary || "待确认" }}</p>
                  <div v-if="openQuestions.length" class="question-list">
                    <p v-for="item in openQuestions" :key="item">待确认：{{ item }}</p>
                  </div>
                </section>
                <section class="req-section">
                  <h4>前端文件</h4>
                  <div v-if="!(design.frontend_files || []).length" class="muted">待确认</div>
                  <div class="file-card" v-for="item in design.frontend_files || []" :key="'f-' + item.path">
                    <div class="file-card-top">
                      <el-button link @click="openFile(item.path)">{{ item.path }}</el-button>
                      <span class="status-pill light">{{ item.status }}</span>
                    </div>
                    <p>{{ item.page || "页面待确认" }}</p>
                    <p class="muted">{{ item.reason || "待确认" }}</p>
                  </div>
                </section>
                <section class="req-section">
                  <h4>后端文件</h4>
                  <div v-if="!(design.backend_files || []).length" class="muted">待确认</div>
                  <div class="file-card" v-for="item in design.backend_files || []" :key="'b-' + item.path">
                    <div class="file-card-top">
                      <el-button link @click="openFile(item.path)">{{ item.path }}</el-button>
                      <span class="status-pill light">{{ item.status }}</span>
                    </div>
                    <p class="muted">{{ item.reason || "待确认" }}</p>
                  </div>
                </section>
                <section class="req-section">
                  <h4>建议如何修改</h4>
                  <div v-if="!(design.changes || []).length" class="muted">待确认</div>
                  <div class="file-card" v-for="(item, index) in design.changes || []" :key="'c-' + index">
                    <div class="file-card-top">
                      <span class="status-pill">{{ item.side }}</span>
                      <el-button link @click="openFile(item.path)">{{ item.path || "路径待确认" }}</el-button>
                    </div>
                    <p>{{ item.how }}</p>
                  </div>
                </section>
                <section class="req-section">
                  <h4>前端修改提示词</h4>
                  <div class="prompt-box">{{ design.frontend_prompt || "待确认" }}</div>
                </section>
                <section class="req-section">
                  <h4>后端修改提示词</h4>
                  <div class="prompt-box">{{ design.backend_prompt || "待确认" }}</div>
                </section>
                <section class="req-section">
                  <h4>工时</h4>
                  <div v-if="currentReq.estimate?.total" class="effort-total">
                    <div><span>最可能</span><strong>{{ currentReq.estimate.total["最可能"] }}</strong><em>人天</em></div>
                    <div><span>乐观</span><strong>{{ currentReq.estimate.total["乐观"] }}</strong><em>人天</em></div>
                    <div><span>悲观</span><strong>{{ currentReq.estimate.total["悲观"] }}</strong><em>人天</em></div>
                  </div>
                  <p v-else class="muted">{{ currentReq.estimate?.reason || "工时尚未算出，不能按 0 人天理解。" }}</p>
                  <div class="effort-line" v-for="(item, index) in currentReq.estimate?.lines || []" :key="'e-' + index">
                    <span>{{ item.title }}</span>
                    <span class="muted">{{ item.role }} · {{ item.complexity }} · 最可能 {{ item["最可能"] }} 人天</span>
                  </div>
                </section>
              </template>
            </div>
            <aside class="card req-side">
              <h3>需要修改的页面</h3>
              <div v-if="currentReq.attachments?.length" class="attach-list">
                <div v-for="item in currentReq.attachments" :key="item.id" class="attach-item">
                  <img v-if="item.kind === 'image' && attachUrls[item.id]" :src="attachUrls[item.id]" :alt="item.filename" />
                  <div>
                    <strong>{{ item.filename }}</strong>
                    <p class="muted">{{ item.extracted_text || "分析后显示识别结果" }}</p>
                  </div>
                </div>
              </div>
              <div v-if="!(design.pages || []).length" class="muted">尚未定位到前端页面。重新分析后，这里会展示页面和修改位置。</div>
              <button
                v-for="page in design.pages || []"
                :key="page.path"
                class="page-chip"
                :class="{ active: selectedPage?.path === page.path }"
                type="button"
                @click="showPage(page)"
              >
                <strong>{{ page.title }}</strong>
                <div class="muted">{{ page.path }}</div>
              </button>
              <div v-if="selectedPage" class="side-block">
                <h4>修改位置</h4>
                <div class="place-card" v-for="place in selectedPage.places || []" :key="place">{{ place }}</div>
                <div v-if="!(selectedPage.places || []).length" class="muted">待确认</div>
                <p class="muted place-reason">{{ selectedPage.reason }}</p>
                <h4>页面预览</h4>
                <iframe v-if="isHtmlPage" class="page-preview" :srcdoc="previewHtml || pageContent" sandbox="allow-same-origin"></iframe>
                <h4>页面源码</h4>
                <pre class="file page-source" v-html="highlightedPage"></pre>
              </div>
            </aside>
          </div>
        </el-tab-pane>

        <el-tab-pane label="流程图" name="flow">
          <el-button type="primary" @click="makeFlow">生成流程图</el-button>
          <div class="card" v-for="c in charts" :key="c.id" style="margin-top: 12px">
            <h3>{{ c.title }}</h3>
            <p>闭环：{{ c.graph.closed ? "是" : "否" }}</p>
            <div class="row">
              <el-tag v-for="n in c.graph.nodes || []" :key="n.id" style="margin: 4px" @click="n.path && openFile(n.path)">{{ n.label }}</el-tag>
            </div>
            <p>主路径：{{ (c.walkthrough.main || []).join(" → ") }}</p>
            <p>异常路径：{{ (c.walkthrough.exception || []).join(" → ") }}</p>
          </div>
        </el-tab-pane>

        <el-tab-pane label="文档中心" name="doc">
          <div class="card row">
            <el-select v-model="docReqId" clearable placeholder="关联需求" style="width: 220px">
              <el-option v-for="r in requirements" :key="r.id" :label="r.title" :value="r.id" />
            </el-select>
            <el-input v-model="template" placeholder="可选模板，使用 {{content}} 插入正文" />
            <el-button type="primary" @click="makeDocs">生成文档</el-button>
          </div>
          <div class="card">
            <el-table :data="docs" @row-click="openDoc">
              <el-table-column prop="title" label="文档" />
              <el-table-column prop="doc_type" label="类型" />
              <el-table-column prop="version" label="版本" />
              <el-table-column prop="status" label="状态" />
            </el-table>
          </div>
          <div class="card" v-if="currentDoc">
            <div class="row">
              <el-button @click="download('md')">导出 Markdown</el-button>
              <el-button @click="download('docx')">导出 Word</el-button>
            </div>
            <pre class="file">{{ currentDoc.markdown }}</pre>
            <h4>追溯</h4>
            <p v-for="(t, i) in currentDoc.traces" :key="i">{{ t.section }} · 需求项 {{ t.item_id || "-" }} · 模块 {{ t.module_id || "-" }} · {{ t.path || "-" }}</p>
            <h4>验收勾选</h4>
            <div v-for="c in currentDoc.checklist" :key="c.id">
              <el-checkbox :model-value="c.checked" @change="toggle(c)">{{ c.text }}</el-checkbox>
            </div>
          </div>
        </el-tab-pane>

        <el-tab-pane label="任务状态" name="job">
          <el-button @click="loadJobs">刷新</el-button>
          <el-table :data="jobs" style="margin-top: 8px">
            <el-table-column prop="id" label="编号" width="80" />
            <el-table-column prop="job_type" label="类型" />
            <el-table-column prop="status" label="状态" />
            <el-table-column prop="step" label="步骤" />
            <el-table-column prop="failed_step" label="失败步骤" />
            <el-table-column prop="error" label="原因" />
            <el-table-column label="操作" width="100">
              <template #default="{ row }">
                <el-button v-if="row.status === '失败'" size="small" @click="retry(row)">重试</el-button>
              </template>
            </el-table-column>
          </el-table>
        </el-tab-pane>
      </el-tabs>
    </div>
    <el-dialog v-model="editOpen" title="修改仓库配置" width="560px">
      <el-form label-width="90px">
        <el-form-item label="名称"><el-input v-model="editForm.name" /></el-form-item>
        <el-form-item label="地址"><el-input v-model="editForm.url" /></el-form-item>
        <el-form-item label="凭证类型">
          <el-select v-model="editForm.auth_type" style="width: 180px">
            <el-option label="Token" value="token" />
            <el-option label="用户名密码" value="password" />
          </el-select>
        </el-form-item>
        <el-form-item label="用户名"><el-input v-model="editForm.username" /></el-form-item>
        <el-form-item label="凭证">
          <el-input v-model="editForm.secret" type="password" show-password placeholder="留空表示不修改已保存的凭证" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="editOpen = false">取消</el-button>
        <el-button type="primary" @click="saveEdit">保存</el-button>
      </template>
    </el-dialog>
    <el-drawer v-model="fileOpen" title="文件证据" size="46%">
      <p>{{ filePath }}</p>
      <pre class="file">{{ fileContent }}</pre>
    </el-drawer>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from "vue";
import { useRoute } from "vue-router";
import { ElMessage, ElMessageBox } from "element-plus";
import api from "../api";

const route = useRoute();
const projectId = route.params.id;
const tab = ref("repo");
const project = ref({});
const repos = ref([]);
const modules = ref([]);
const deps = ref([]);
const openedDeps = ref([]);
const DEP_LABELS = {
  mysql: "MySQL",
  redis: "Redis",
  nacos: "Nacos",
  elasticsearch: "Elasticsearch",
  fastdfs: "FastDFS",
  sentinel: "Sentinel",
  logstash: "Logstash",
  rabbitmq: "RabbitMQ",
  "object-storage": "对象存储",
  zookeeper: "ZooKeeper",
  kafka: "Kafka",
  mongodb: "MongoDB",
};
const DEP_ORDER = ["nacos", "mysql", "redis", "elasticsearch", "fastdfs", "sentinel", "logstash", "rabbitmq", "kafka", "mongodb", "zookeeper", "object-storage"];
const depGroups = computed(() => {
  const groups = {};
  for (const item of deps.value) {
    const kind = item.kind || "unknown";
    if (!groups[kind]) groups[kind] = { kind, label: DEP_LABELS[kind] || kind, items: [] };
    groups[kind].items.push(item);
  }
  return Object.values(groups).sort((a, b) => {
    const ai = DEP_ORDER.indexOf(a.kind);
    const bi = DEP_ORDER.indexOf(b.kind);
    return (ai < 0 ? 99 : ai) - (bi < 0 ? 99 : bi);
  });
});
const apis = ref([]);
const openedApis = ref([]);
const apiGroups = computed(() => {
  const groups = {};
  for (const item of apis.value) {
    const name = item.name || "其他外部接口";
    if (!groups[name]) groups[name] = { name, items: [] };
    groups[name].items.push(item);
  }
  return Object.values(groups);
});
const requirements = ref([]);
const charts = ref([]);
const docs = ref([]);
const jobs = ref([]);
const currentReq = ref(null);
const currentDoc = ref(null);
const moduleFilter = ref("");
const focusOnly = ref(false);
const docReqId = ref(null);
const template = ref("");
const fileOpen = ref(false);
const filePath = ref("");
const fileContent = ref("");
const repoForm = reactive({ name: "", url: "", auth_type: "token", username: "", secret: "", host_type: "git" });
const editOpen = ref(false);
const editForm = reactive({ id: null, name: "", url: "", auth_type: "token", username: "", secret: "", host_type: "git" });
const reqForm = reactive({ title: "", description: "", constraints: "" });
const reqFiles = ref([]);
const reqSaving = ref(false);
const attachUrls = ref({});
const selectedPage = ref(null);
const pageContent = ref("");
const previewHtml = ref("");
const previewUrls = [];
const design = computed(() => currentReq.value?.solution || {});
const openQuestions = computed(() => {
  const rows = [...(design.value.open_questions || []), ...(currentReq.value?.analysis?.open_questions || [])];
  return [...new Set(rows.map((item) => String(item || "").trim()).filter(Boolean))];
});
const hasDesign = computed(() => Array.isArray(design.value.frontend_files) || Array.isArray(design.value.pages) || Boolean(design.value.summary && design.value.frontend_prompt));
const isHtmlPage = computed(() => /\.(html?|jsp)$/i.test(selectedPage.value?.path || ""));
const highlightedPage = computed(() => {
  const escaped = escapeHtml(pageContent.value || "");
  let html = escaped;
  for (const place of selectedPage.value?.places || []) {
    const raw = String(place || "");
    const snippet = (raw.match(/第\d+行：(.+)/) || [])[1] || raw;
    const needle = escapeHtml(snippet.replace(/`/g, "").trim());
    if (needle.length < 2 || !html.includes(needle)) continue;
    html = html.split(needle).join(`<mark>${needle}</mark>`);
  }
  return html;
});

function pretty(v) { return JSON.stringify(v || {}, null, 2); }
function escapeHtml(text) {
  return String(text).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

async function loadProject() { project.value = (await api.get(`/projects/${projectId}`)).data; }
async function loadRepos() { repos.value = (await api.get(`/projects/${projectId}/repos`)).data; }
async function loadModules() {
  const params = {};
  if (moduleFilter.value) params.category = moduleFilter.value;
  if (focusOnly.value) params.focus = true;
  modules.value = (await api.get(`/projects/${projectId}/modules`, { params })).data;
}
async function loadDeps() {
  deps.value = (await api.get(`/projects/${projectId}/dependencies`)).data.map((d) => ({ ...d, password: "" }));
}
async function loadApis() { apis.value = (await api.get(`/projects/${projectId}/external-apis`)).data; }
async function loadReqs() { requirements.value = (await api.get(`/projects/${projectId}/requirements`)).data; }
async function loadCharts() { charts.value = (await api.get(`/projects/${projectId}/flowcharts`)).data; }
async function loadDocs() { docs.value = (await api.get(`/projects/${projectId}/docs`)).data; }
async function loadJobs() { jobs.value = (await api.get(`/projects/${projectId}/jobs`)).data; }

async function waitJob(jobId) {
  for (let i = 0; i < 600; i++) {
    const { data } = await api.get(`/jobs/${jobId}`);
    if (["完成", "失败", "待确认"].includes(data.status)) {
      if (data.status === "失败") ElMessage.error(data.error || "任务失败");
      return data;
    }
    await new Promise((r) => setTimeout(r, 1000));
  }
}

function openEdit(row) {
  editForm.id = row.id;
  editForm.name = row.name;
  editForm.url = row.url;
  editForm.auth_type = row.auth_type || "token";
  editForm.username = row.username || "";
  editForm.secret = "";
  editForm.host_type = row.host_type || "git";
  editOpen.value = true;
}
async function saveEdit() {
  try {
    await api.patch(`/repos/${editForm.id}`, editForm);
    editOpen.value = false;
    ElMessage.success("仓库配置已保存。地址或凭证有变化时，请重新索引。");
    await loadRepos();
  } catch (e) {
    ElMessage.error(e.response?.data?.detail || "保存失败");
  }
}
async function addRepo() {
  await api.post(`/projects/${projectId}/repos`, repoForm);
  repoForm.secret = "";
  await loadRepos();
}
async function indexRepo(row) {
  const { data } = await api.post(`/repos/${row.id}/index`);
  ElMessage.info("索引已开始");
  await waitJob(data.job_id);
  await Promise.all([loadRepos(), loadModules(), loadDeps(), loadApis(), loadJobs()]);
}
async function saveModule(m) {
  await api.patch(`/modules/${m.id}`, { category: m.category, focus: m.focus, responsibility: m.responsibility });
  ElMessage.success("已保存，后续索引会保留该纠正");
}
async function testDep(d) {
  const { data } = await api.post(`/dependencies/${d.id}/test`, d);
  d.last_test = data.status;
  d.last_test_detail = data.detail;
}
async function testApi(a, second) {
  if (a.method !== "GET" && a.method !== "HEAD" && !second) {
    await ElMessageBox.confirm("该调用可能改动外部数据，确认继续测试？", "二次确认");
    second = true;
  }
  const { data } = await api.post(`/external-apis/${a.id}/test`, { confirmed: true, second_confirm: second, url: a.url, method: a.method });
  a.last_test = JSON.stringify(data);
}
function onReqFile(_file, fileList) { reqFiles.value = fileList; }
function onReqFileRemove(_file, fileList) { reqFiles.value = fileList; }
async function createReq() {
  if (!reqForm.title || !reqForm.description) {
    ElMessage.warning("请填写需求标题和描述");
    return;
  }
  reqSaving.value = true;
  try {
    const { data } = await api.post(`/projects/${projectId}/requirements`, reqForm);
    for (const item of reqFiles.value) {
      const form = new FormData();
      form.append("file", item.raw);
      await api.post(`/requirements/${data.id}/attachments`, form);
    }
    const started = await api.post(`/requirements/${data.id}/analyze`);
    await waitJob(started.data.job_id);
    reqFiles.value = [];
    reqForm.title = "";
    reqForm.description = "";
    reqForm.constraints = "";
    await loadReqs();
    await openReq({ id: data.id });
  } catch (e) {
    ElMessage.error(e.response?.data?.detail || "需求分析失败");
  } finally {
    reqSaving.value = false;
  }
}
async function openReq(row) {
  currentReq.value = (await api.get(`/requirements/${row.id}`)).data;
  Object.values(attachUrls.value).forEach((url) => URL.revokeObjectURL(url));
  const next = {};
  for (const item of currentReq.value.attachments || []) {
    if (item.kind !== "image") continue;
    const res = await api.get(`/requirements/${currentReq.value.id}/attachments/${item.id}`, { responseType: "blob" });
    next[item.id] = URL.createObjectURL(res.data);
  }
  attachUrls.value = next;
  const firstPage = currentReq.value.solution?.pages?.[0];
  if (firstPage) await showPage(firstPage);
  else {
    selectedPage.value = null;
    pageContent.value = "";
  }
}
function resolvePageAsset(pagePath, rel) {
  if (!rel || /^(https?:|data:|blob:|mailto:|#)/i.test(rel)) return "";
  const base = pagePath.replace(/\\/g, "/").split("/").slice(0, -1);
  for (const part of rel.replace(/\\/g, "/").split("/")) {
    if (!part || part === ".") continue;
    if (part === "..") base.pop();
    else base.push(part);
  }
  return base.join("/");
}
async function fetchRawBlob(path) {
  const res = await api.get(`/projects/${projectId}/raw`, { params: { path }, responseType: "blob" });
  return res.data;
}
async function blobUrlFor(path) {
  const blob = await fetchRawBlob(path);
  const url = URL.createObjectURL(blob);
  previewUrls.push(url);
  return url;
}
async function rewriteCss(cssText, cssPath) {
  const matches = [...cssText.matchAll(/url\((['"]?)([^'")]+)\1\)/g)];
  let next = cssText;
  for (const match of matches) {
    const resolved = resolvePageAsset(cssPath, match[2]);
    if (!resolved) continue;
    try {
      const url = await blobUrlFor(resolved);
      next = next.split(match[0]).join(`url("${url}")`);
    } catch (e) {
      continue;
    }
  }
  return next;
}
async function buildPreview(html, pagePath) {
  previewUrls.splice(0).forEach((url) => URL.revokeObjectURL(url));
  const matches = [...html.matchAll(/\s(?:src|href)=["']([^"']+)["']/g)];
  let next = html;
  for (const match of matches) {
    const resolved = resolvePageAsset(pagePath, match[1]);
    if (!resolved) continue;
    try {
      if (resolved.toLowerCase().endsWith(".css")) {
        const cssBlob = await fetchRawBlob(resolved);
        const cssText = await rewriteCss(await cssBlob.text(), resolved);
        const url = URL.createObjectURL(new Blob([cssText], { type: "text/css" }));
        previewUrls.push(url);
        next = next.split(match[1]).join(url);
      } else if (/\.(png|jpe?g|gif|webp|svg|css)$/i.test(resolved)) {
        const url = await blobUrlFor(resolved);
        next = next.split(match[1]).join(url);
      }
    } catch (e) {
      continue;
    }
  }
  previewHtml.value = next;
}
async function showPage(page) {
  selectedPage.value = page;
  previewHtml.value = "";
  if (!page?.path) {
    pageContent.value = "";
    return;
  }
  try {
    const { data } = await api.get(`/projects/${projectId}/files`, { params: { path: page.path } });
    pageContent.value = data.content || "";
    if (/\.(html?|jsp)$/i.test(page.path)) await buildPreview(pageContent.value, page.path);
  } catch (e) {
    pageContent.value = e.response?.data?.detail || "页面文件读取失败";
  }
}
async function reanalyzeReq() {
  if (!currentReq.value) return;
  reqSaving.value = true;
  try {
    const started = await api.post(`/requirements/${currentReq.value.id}/analyze`);
    await waitJob(started.data.job_id);
    await loadReqs();
    await openReq(currentReq.value);
  } catch (e) {
    ElMessage.error(e.response?.data?.detail || "需求分析失败");
  } finally {
    reqSaving.value = false;
  }
}
async function freezeReq() {
  try {
    await api.post(`/requirements/${currentReq.value.id}/freeze`);
    await openReq(currentReq.value);
  } catch (e) {
    ElMessage.error(e.response?.data?.detail || "不能冻结");
  }
}
async function makeFlow() {
  const { data } = await api.post(`/projects/${projectId}/flowcharts`);
  await waitJob(data.job_id);
  await loadCharts();
}
async function makeDocs() {
  const { data } = await api.post(`/projects/${projectId}/docs`, {
    requirement_id: docReqId.value,
    template: template.value,
  });
  await waitJob(data.job_id);
  await loadDocs();
}
async function openDoc(row) { currentDoc.value = (await api.get(`/docs/${row.id}`)).data; }
async function toggle(c) {
  const { data } = await api.post(`/checklist/${c.id}`);
  c.checked = data.checked;
}
async function download(fmt) {
  const res = await api.get(`/docs/${currentDoc.value.id}/export`, { params: { fmt }, responseType: "blob" });
  const url = URL.createObjectURL(res.data);
  const a = document.createElement("a");
  a.href = url;
  a.download = `${currentDoc.value.title}.${fmt === "docx" ? "docx" : "md"}`;
  a.click();
  URL.revokeObjectURL(url);
}
async function retry(row) {
  await api.post(`/jobs/${row.id}/retry`);
  await loadJobs();
}
async function openFile(path) {
  if (!path) return;
  const { data } = await api.get(`/projects/${projectId}/files`, { params: { path } });
  filePath.value = data.path;
  fileContent.value = data.content;
  fileOpen.value = true;
}

onMounted(async () => {
  await loadProject();
  await Promise.all([loadRepos(), loadModules(), loadDeps(), loadApis(), loadReqs(), loadCharts(), loadDocs(), loadJobs()]);
});
</script>
