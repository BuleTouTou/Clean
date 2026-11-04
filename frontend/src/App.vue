<script setup lang="ts">
import { watch } from "vue";
import { RouterView } from "vue-router";
import { useQueryClient } from "@tanstack/vue-query";
import AppLayout from "./layouts/AppLayout.vue";
import { authState } from "./auth";

const queryClient = useQueryClient();
watch(() => authState.user?.id, (userId, previousId) => {
  if (previousId == null || userId === previousId) return;
  queryClient.clear();
  for (const key of ["clean-upload-task", "clean-mapping-task", "clean-building-review-task", "housing-cleaner-role-export-mode"]) {
    sessionStorage.removeItem(key);
  }
}, { flush: "sync" });
</script>

<template>
  <AppLayout>
    <RouterView v-slot="{ Component, route }">
      <KeepAlive v-if="authState.user && !['/login', '/change-password'].includes(route.path)"
        :key="authState.user.id" :include="['CleaningWorkspace', 'PhoneDetectionWorkspace']">
        <component :is="Component" :key="route.path" />
      </KeepAlive>
      <component :is="Component" v-else />
    </RouterView>
  </AppLayout>
</template>
