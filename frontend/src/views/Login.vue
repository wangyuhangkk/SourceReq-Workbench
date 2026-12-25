<template>
  <div class="page" style="max-width: 420px; padding-top: 12vh;">
    <div class="card">
      <h2>源码驱动的项目理解与需求工作台</h2>
      <p class="muted">产品经理、项目经理、技术经理共用的一期工作台</p>
      <el-form @submit.prevent="submit">
        <el-form-item label="用户名"><el-input v-model="username" /></el-form-item>
        <el-form-item label="密码"><el-input v-model="password" type="password" show-password /></el-form-item>
        <el-button type="primary" native-type="submit" :loading="loading" style="width: 100%">登录</el-button>
      </el-form>
      <p v-if="error" style="color:#b42318">{{ error }}</p>
      <p class="muted">初始账号 admin / admin123</p>
    </div>
  </div>
</template>

<script setup>
import { ref } from "vue";
import { useRouter } from "vue-router";
import api from "../api";

const router = useRouter();
const username = ref("admin");
const password = ref("admin123");
const loading = ref(false);
const error = ref("");

async function submit() {
  loading.value = true;
  error.value = "";
  try {
    const { data } = await api.post("/auth/login", { username: username.value, password: password.value });
    localStorage.setItem("token", data.token);
    router.push("/");
  } catch (e) {
    error.value = e.response?.data?.detail || "登录失败";
  } finally {
    loading.value = false;
  }
}
</script>
