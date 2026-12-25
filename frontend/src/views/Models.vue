<template>
  <div>
    <div class="topbar">
      <div class="brand">模型配置</div>
      <el-button @click="$router.push('/')">返回项目</el-button>
    </div>
    <div class="page">
      <div class="card">
        <h3>当前生效模型</h3>
        <p>模型：{{ runtime.model_name || "未配置" }}</p>
        <p>来源：{{ runtime.source || "未配置" }}</p>
        <p>可调用：{{ runtime.callable ? "是" : "否" }}</p>
        <p v-if="runtime.launch_model" class="muted">启动工具识别到：{{ runtime.launch_tool }} / {{ runtime.launch_model }}</p>
        <p v-if="!runtime.callable" class="muted">若只识别到模型名称，请补齐接口地址和凭证后再分析。</p>
      </div>
      <div class="card">
        <h3>新增或更新</h3>
        <el-form label-width="120px">
          <el-form-item label="配置名称"><el-input v-model="form.name" /></el-form-item>
          <el-form-item label="模型名称"><el-input v-model="form.model_name" /></el-form-item>
          <el-form-item label="接口地址"><el-input v-model="form.base_url" placeholder="https://host/v1" /></el-form-item>
          <el-form-item label="凭证"><el-input v-model="form.api_key" type="password" show-password placeholder="已配置时留空表示不修改" /></el-form-item>
          <el-form-item label="允许代码出域"><el-switch v-model="form.allow_code_egress" /></el-form-item>
          <el-form-item label="设为系统默认"><el-switch v-model="form.is_default" /></el-form-item>
          <el-button type="primary" @click="save">保存</el-button>
        </el-form>
      </div>
      <div class="card">
        <el-table :data="models">
          <el-table-column prop="name" label="名称" />
          <el-table-column prop="model_name" label="模型" />
          <el-table-column prop="base_url" label="接口" />
          <el-table-column label="凭证">
            <template #default="{ row }">{{ row.api_key_configured ? "已配置" : "未配置" }}</template>
          </el-table-column>
          <el-table-column label="可调用">
            <template #default="{ row }">{{ row.callable ? "是" : "否" }}</template>
          </el-table-column>
          <el-table-column label="默认">
            <template #default="{ row }">{{ row.is_default ? "是" : "" }}</template>
          </el-table-column>
        </el-table>
      </div>
    </div>
  </div>
</template>

<script setup>
import { onMounted, reactive, ref } from "vue";
import { ElMessage } from "element-plus";
import api from "../api";

const models = ref([]);
const runtime = ref({});
const form = reactive({
  name: "",
  model_name: "",
  base_url: "",
  api_key: "",
  allow_code_egress: true,
  is_default: true,
  enabled: true,
  timeout_sec: 60,
  provider: "openai-compatible",
});

async function load() {
  runtime.value = (await api.get("/runtime/model")).data;
  models.value = (await api.get("/model-configs")).data;
  if (!form.model_name && runtime.value.launch_model) {
    form.name = runtime.value.launch_model;
    form.model_name = runtime.value.launch_model;
  }
}
async function save() {
  await api.put("/model-configs", form);
  ElMessage.success("已保存");
  form.api_key = "";
  await load();
}
onMounted(load);
</script>
