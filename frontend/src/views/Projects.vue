<template>
  <div>
    <div class="topbar">
      <div class="brand">源码驱动的项目理解与需求工作台</div>
      <div class="row">
        <el-button @click="$router.push('/models')">模型配置</el-button>
        <el-button @click="logout">退出</el-button>
      </div>
    </div>
    <div class="page">
      <div class="card">
        <div class="row" style="justify-content: space-between;">
          <h3 style="margin:0">项目</h3>
          <el-button type="primary" @click="show = true">创建项目</el-button>
        </div>
        <el-table :data="projects" style="margin-top: 12px" @row-click="open">
          <el-table-column prop="name" label="名称" />
          <el-table-column prop="description" label="说明" />
          <el-table-column label="代码出域">
            <template #default="{ row }">{{ row.code_egress_allowed ? "允许" : "不出域" }}</template>
          </el-table-column>
        </el-table>
      </div>
    </div>
    <el-dialog v-model="show" title="创建项目" width="480px">
      <el-form label-width="110px">
        <el-form-item label="名称"><el-input v-model="form.name" /></el-form-item>
        <el-form-item label="说明"><el-input v-model="form.description" /></el-form-item>
        <el-form-item label="代码不出域"><el-switch v-model="noEgress" /></el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="show = false">取消</el-button>
        <el-button type="primary" @click="create">创建</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { onMounted, reactive, ref } from "vue";
import { useRouter } from "vue-router";
import api from "../api";

const router = useRouter();
const projects = ref([]);
const show = ref(false);
const noEgress = ref(false);
const form = reactive({ name: "", description: "" });

async function load() {
  const { data } = await api.get("/projects");
  projects.value = data;
}
function open(row) { router.push(`/projects/${row.id}`); }
async function create() {
  const { data } = await api.post("/projects", { ...form, code_egress_allowed: !noEgress.value });
  show.value = false;
  router.push(`/projects/${data.id}`);
}
function logout() {
  localStorage.removeItem("token");
  router.push("/login");
}
onMounted(load);
</script>
