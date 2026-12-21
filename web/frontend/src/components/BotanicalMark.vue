<script setup lang="ts">
withDefaults(defineProps<{ size?: number }>(), { size: 36 })
</script>

<template>
  <svg
    class="botanical-mark"
    :width="size"
    :height="size"
    viewBox="0 0 48 48"
    fill="none"
    aria-hidden="true"
    focusable="false"
  >
    <circle cx="24" cy="24" r="23" fill="#E6F2EC" />
    <path d="M24 38.5V21" stroke="#1C846A" stroke-width="2" stroke-linecap="round" />
    <path d="M24 28.6c-6.5 0-10.5-3.6-11-9.6 6.2-.4 10.4 3 11 9.6z" fill="#2A967C" />
    <path d="M24 24.2c5.8 0 9.8-3.4 10.4-8.9-5.9-.4-9.8 2.9-10.4 8.9z" fill="#83C3B1" />
    <circle cx="33" cy="13" r="4.2" fill="#F2A465" />
    <g stroke="#E38B4F" stroke-width="1.7" stroke-linecap="round">
      <path d="M33 6.4V4.8" />
      <path d="M39.6 13h1.6" />
      <path d="M37.7 8.3l1.2-1.2" />
    </g>
  </svg>
</template>

<style scoped>
.botanical-mark {
  display: block;
  flex: none;
}
</style>
