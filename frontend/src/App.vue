<script setup lang="ts">
import { dateZhCN, zhCN, type GlobalThemeOverrides } from 'naive-ui';
import AppShell from '@/components/AppShell.vue';

const themeOverrides: GlobalThemeOverrides = {
  common: {
    primaryColor: '#2a8c82',
    primaryColorHover: '#237a71',
    primaryColorPressed: '#1c655e',
    primaryColorSuppl: '#2a8c82',
    infoColor: '#1f6678',
    successColor: '#2f8a70',
    warningColor: '#c9872f',
    errorColor: '#dd7549',
    borderRadius: '12px',
    borderRadiusSmall: '8px',
    fontFamily:
      '"Noto Sans SC", "PingFang SC", "Microsoft YaHei UI", "Microsoft YaHei", sans-serif',
    fontFamilyMono: 'ui-monospace, "Cascadia Code", Consolas, monospace',
  },
  Button: {
    borderRadiusMedium: '12px',
    borderRadiusLarge: '14px',
    borderRadiusSmall: '9px',
    fontWeight: '600',
    fontWeightStrong: '600',
  },
  Input: {
    borderRadius: '12px',
    borderHover: '1px solid #2a8c82',
    borderFocus: '1px solid #2a8c82',
    boxShadowFocus: '0 0 0 4px rgba(42, 140, 130, 0.14)',
  },
  Select: {
    peers: {
      InternalSelection: {
        borderRadius: '12px',
      },
    },
  },
  Card: {
    borderRadius: '20px',
  },
  Tag: {
    borderRadius: '999px',
  },
  Message: {
    borderRadius: '12px',
  },
};
</script>

<template>
  <n-config-provider :theme-overrides="themeOverrides" :locale="zhCN" :date-locale="dateZhCN">
    <n-message-provider>
      <n-dialog-provider>
        <app-shell />
      </n-dialog-provider>
    </n-message-provider>
  </n-config-provider>
</template>
