<script setup lang="ts">
import { computed, h } from "vue";
import { RouterLink, useRoute, useRouter } from "vue-router";
import {
  NButton,
  NConfigProvider,
  NLayout,
  NLayoutContent,
  NLayoutSider,
  NMenu,
  NMessageProvider,
} from "naive-ui";
import type { GlobalThemeOverrides } from "naive-ui";
import { authState, logout } from "../auth";

const route = useRoute();
const router = useRouter();
const publicPage = computed(() => ["/login", "/change-password"].includes(route.path));
const menu = computed(() => route.path.startsWith("/review-memory") ? "memory" : route.path.startsWith("/personnel") ? "personnel" : route.path.startsWith("/phone-detection") ? "phone" : route.path.startsWith("/estate-dictionary") ? "dictionary" : route.path.startsWith("/users") ? "users" : route.path.startsWith("/reports") ? "reports" : "task");
const menuOptions = computed(() => [
  { label: () => h(RouterLink, { to: "/phone-detection" }, { default: () => "号码检测" }), key: "phone" },
  { label: () => h(RouterLink, { to: "/personnel" }, { default: () => "人员资料" }), key: "personnel" },
  { label: () => h(RouterLink, { to: "/" }, { default: () => "数据清洗" }), key: "task" },
  { label: () => h(RouterLink, { to: "/estate-dictionary" }, { default: () => "楼盘字典" }), key: "dictionary" },
  { label: () => h(RouterLink, { to: "/review-memory" }, { default: () => "确认记忆" }), key: "memory" },
  { label: () => h(RouterLink, { to: "/reports" }, { default: () => "历史报告" }), key: "reports" },
  ...(authState.user?.role === "admin"
    ? [{ label: () => h(RouterLink, { to: "/users" }, { default: () => "用户管理" }), key: "users" }]
    : []),
]);

const themeOverrides: GlobalThemeOverrides = {
  common: {
    primaryColor: "#6510ad",
    primaryColorHover: "#7623bd",
    primaryColorPressed: "#4f087f",
    primaryColorSuppl: "#8b45c7",
  },
};

function navigate(key: string) {
  router.push(key === "memory" ? "/review-memory" : key === "personnel" ? "/personnel" : key === "phone" ? "/phone-detection" : key === "dictionary" ? "/estate-dictionary" : key === "reports" ? "/reports" : key === "users" ? "/users" : "/");
}

async function signOut() {
  await logout();
  await router.replace("/login");
}
</script>

<template>
  <n-config-provider :theme-overrides="themeOverrides">
    <n-message-provider>
      <div v-if="publicPage" class="min-h-screen bg-slate-50">
        <slot />
      </div>
      <div v-else class="app-shell">
        <header class="app-mobile-navigation">
          <div class="app-mobile-brand"><strong>房准</strong><div><span>{{ authState.user?.name }}</span><n-button size="small" ghost color="#fff" @click="signOut">退出登录</n-button></div></div>
          <n-menu :value="menu" :options="menuOptions" mode="horizontal" responsive inverted @update:value="navigate" />
        </header>
        <n-layout has-sider class="app-workspace bg-slate-50">
        <n-layout-sider bordered :width="250" class="app-sidebar !bg-[#6510ad]">
          <div class="px-6 py-7 text-white">
            <div class="text-xl font-bold tracking-widest">房准</div>
            <div class="mt-2 text-xs text-slate-300">房源数据清洗平台</div>
          </div>
          <n-menu :value="menu" :options="menuOptions" inverted @update:value="navigate" />
          <div class="absolute bottom-5 left-0 right-0 px-6 text-sm text-white">
            <div class="font-medium">{{ authState.user?.name }}</div>
            <div class="mb-3 mt-1 text-xs text-slate-300">{{ authState.user?.username }} · {{ authState.user?.role === "admin" ? "管理员" : "普通用户" }}</div>
            <n-button size="small" secondary block @click="signOut">退出登录</n-button>
          </div>
        </n-layout-sider>
        <n-layout-content class="app-content min-h-0 min-w-0 flex-1 overflow-auto p-6 md:p-10">
          <div class="w-full max-w-none">
            <slot />
          </div>
        </n-layout-content>
      </n-layout>
      </div>
    </n-message-provider>
  </n-config-provider>
</template>

<style scoped>
.app-shell { display: flex; flex-direction: column; width: 100%; height: 100vh; height: 100dvh; overflow: hidden; }
.app-workspace { flex: 1; min-height: 0; width: 100%; }
.app-mobile-navigation { display: none; }
@media (max-width: 768px) {
  .app-sidebar { display: none !important; }
  .app-content { padding: 12px !important; }
  .app-mobile-navigation { display: block; flex-shrink: 0; min-width: 0; background: #6510ad; color: white; }
  .app-mobile-brand { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 12px 16px 4px; }
  .app-mobile-brand strong { font-size: 20px; letter-spacing: 2px; }
  .app-mobile-brand > div { display: flex; align-items: center; gap: 12px; min-width: 0; font-size: 12px; }
  .app-mobile-brand span { max-width: 140px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .app-mobile-navigation :deep(.n-menu) { padding: 0 4px; }
  .app-mobile-navigation :deep(.n-menu-item-content) { padding: 0 12px; }
}
</style>
