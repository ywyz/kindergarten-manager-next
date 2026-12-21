<script setup lang="ts">
withDefaults(defineProps<{ name: string; size?: number }>(), { size: 20 })
</script>

<template>
  <svg
    class="base-icon"
    :width="size"
    :height="size"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    stroke-width="1.7"
    stroke-linecap="round"
    stroke-linejoin="round"
    aria-hidden="true"
    focusable="false"
  >
    <template v-if="name === 'leaf'">
      <path d="M5 19c.8-7.2 5.2-11.6 14-13-.4 8.4-4.8 12.8-12.6 13.6" />
      <path d="M5 19c2.8-3.9 5.8-6.4 9.2-8.4" />
    </template>
    <template v-else-if="name === 'sun'">
      <circle cx="12" cy="12" r="4" />
      <path d="M12 3.2v1.9M12 18.9v1.9M3.2 12h1.9M18.9 12h1.9M5.8 5.8l1.3 1.3M16.9 16.9l1.3 1.3M18.2 5.8l-1.3 1.3M7.1 16.9l-1.3 1.3" />
    </template>
    <template v-else-if="name === 'refresh'">
      <path d="M20 11.2a8 8 0 0 0-14.2-4.6L4.2 8.2" />
      <path d="M4.2 4.2v4h4" />
      <path d="M4 12.8a8 8 0 0 0 14.2 4.6l1.6-1.6" />
      <path d="M19.8 19.8v-4h-4" />
    </template>
    <template v-else-if="name === 'switch'">
      <path d="M10 4H6.5A2.5 2.5 0 0 0 4 6.5v11A2.5 2.5 0 0 0 6.5 20H10" />
      <path d="M15 8l4 4-4 4" />
      <path d="M19 12H9.5" />
    </template>
    <template v-else-if="name === 'check'">
      <path d="M5 12.6l4.4 4.4L19 7.4" />
    </template>
    <template v-else-if="name === 'check-circle'">
      <circle cx="12" cy="12" r="8.6" />
      <path d="M8.2 12.3l2.6 2.6 5-5.2" />
    </template>
    <template v-else-if="name === 'lock'">
      <rect x="5" y="10.5" width="14" height="9.5" rx="2.4" />
      <path d="M8.2 10.5V8a3.8 3.8 0 0 1 7.6 0v2.5" />
      <circle cx="12" cy="15.2" r="1.1" fill="currentColor" stroke="none" />
    </template>
    <template v-else-if="name === 'clock'">
      <circle cx="12" cy="12" r="8.6" />
      <path d="M12 7.4V12l3 1.9" />
    </template>
    <template v-else-if="name === 'edit'">
      <path d="M4.2 19.8l4.3-.9L19 8.4a2.1 2.1 0 0 0-3-3L5.5 15.9l-1.3 3.9z" />
      <path d="M13.8 6.8l3 3" />
      <path d="M4 21h16" />
    </template>
    <template v-else-if="name === 'calendar'">
      <rect x="4" y="5.4" width="16" height="14.6" rx="3" />
      <path d="M8 3.2v4M16 3.2v4M4 10h16" />
    </template>
    <template v-else-if="name === 'eye'">
      <path d="M2.8 12S6.2 5.8 12 5.8 21.2 12 21.2 12 17.8 18.2 12 18.2 2.8 12 2.8 12z" />
      <circle cx="12" cy="12" r="2.7" />
    </template>
    <template v-else-if="name === 'close'">
      <path d="M6 6l12 12M18 6L6 18" />
    </template>
    <template v-else-if="name === 'alert'">
      <path d="M12 4.2l8.8 15.2H3.2L12 4.2z" />
      <path d="M12 9.6v4.2" />
      <circle cx="12" cy="16.6" r=".9" fill="currentColor" stroke="none" />
    </template>
    <template v-else-if="name === 'info'">
      <circle cx="12" cy="12" r="8.6" />
      <path d="M12 11v5" />
      <circle cx="12" cy="8.1" r=".9" fill="currentColor" stroke="none" />
    </template>
    <template v-else-if="name === 'chevron-down'">
      <path d="M6 9.2l6 6 6-6" />
    </template>
    <template v-else-if="name === 'chevron-left'">
      <path d="M15 6l-6 6 6 6" />
    </template>
    <template v-else-if="name === 'chevron-right'">
      <path d="M9 6l6 6-6 6" />
    </template>
    <template v-else-if="name === 'arrow-right'">
      <path d="M5 12h13.5" />
      <path d="M13 6.5l5.5 5.5-5.5 5.5" />
    </template>
    <template v-else-if="name === 'undo'">
      <path d="M8.5 6.8L4.2 11l4.3 4.2" />
      <path d="M4.2 11h9.6a5.1 5.1 0 0 1 0 10.2h-2" />
    </template>
    <template v-else-if="name === 'eraser'">
      <path d="M8.6 19.8h10.6" />
      <path d="M4.5 14.9l8.2-8.2a2 2 0 0 1 2.8 0l2.6 2.6a2 2 0 0 1 0 2.8L11.2 19H8.1l-3.6-3.4a.8.8 0 0 1 0-.7z" />
      <path d="M9.6 10.2l4.7 4.7" />
    </template>
    <template v-else-if="name === 'save'">
      <path d="M12 4.2v10.6" />
      <path d="M7.6 11l4.4 4.4 4.4-4.4" />
      <path d="M5 20h14" />
    </template>
    <template v-else-if="name === 'users'">
      <circle cx="9" cy="8.2" r="3.2" />
      <path d="M3 19.2c.5-3.4 2.8-5.3 6-5.3s5.5 1.9 6 5.3" />
      <path d="M15.8 5.4a3 3 0 0 1 0 5.8" />
      <path d="M17.4 14.1c2 .6 3.2 2.3 3.6 4.8" />
    </template>
    <template v-else-if="name === 'dice'">
      <rect x="4" y="4" width="16" height="16" rx="3.6" />
      <circle cx="9" cy="9" r="1.1" fill="currentColor" stroke="none" />
      <circle cx="15" cy="15" r="1.1" fill="currentColor" stroke="none" />
      <circle cx="15" cy="9" r="1.1" fill="currentColor" stroke="none" />
      <circle cx="9" cy="15" r="1.1" fill="currentColor" stroke="none" />
    </template>
    <template v-else-if="name === 'sparkles'">
      <path d="M11 4.5l1.6 4.4 4.4 1.6-4.4 1.6L11 16.5l-1.6-4.4L5 10.5l4.4-1.6L11 4.5z" />
      <path d="M18 14.5l.8 2 2 .8-2 .8-.8 2-.8-2-2-.8 2-.8.8-2z" />
    </template>
    <template v-else-if="name === 'compass'">
      <circle cx="12" cy="12" r="8.6" />
      <path d="M15.4 8.6l-1.9 4.9-4.9 1.9 1.9-4.9 4.9-1.9z" />
    </template>
    <template v-else-if="name === 'feather'">
      <path d="M19.4 4.6c-4.8-.9-8.9.6-11 3.8-1.4 2.2-1.6 4.7-.9 7.2l7.3-7.3" />
      <path d="M7.5 15.6L4.2 20" />
      <path d="M10.6 12.8l3.2.4M13.2 10.2l2.8.3" />
    </template>
    <template v-else>
      <circle cx="12" cy="12" r="8" />
    </template>
  </svg>
</template>
