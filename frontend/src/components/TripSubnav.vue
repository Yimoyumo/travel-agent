<script setup lang="ts">
import { Bot, Map, Package, Shield } from '@lucide/vue';

const props = defineProps<{
  tripId: string;
  active: 'detail' | 'agents' | 'approval' | 'package';
}>();

const links = [
  { key: 'detail', label: '行程详情', icon: Map, suffix: '' },
  { key: 'agents', label: '执行状态', icon: Bot, suffix: '/agents' },
  { key: 'approval', label: '校验与审批', icon: Shield, suffix: '/approval' },
  { key: 'package', label: '行程交付包', icon: Package, suffix: '/package' },
] as const;
</script>

<template>
  <nav class="subnav" aria-label="行程子页面">
    <router-link
      v-for="link in links"
      :key="link.key"
      :to="`/trips/${props.tripId}${link.suffix}`"
      :aria-current="props.active === link.key ? 'page' : undefined"
    >
      <component :is="link.icon" :size="15" />{{ link.label }}
    </router-link>
  </nav>
</template>
