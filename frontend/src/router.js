import { createRouter, createWebHistory } from "vue-router";
import Login from "./views/Login.vue";
import Projects from "./views/Projects.vue";
import Models from "./views/Models.vue";
import Project from "./views/Project.vue";

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: "/login", component: Login },
    { path: "/", component: Projects },
    { path: "/models", component: Models },
    { path: "/projects/:id", component: Project },
  ],
});

router.beforeEach((to) => {
  if (to.path !== "/login" && !localStorage.getItem("token")) return "/login";
});

export default router;
