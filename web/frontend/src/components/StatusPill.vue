<script setup lang="ts">
import type { StatusTone } from '../core/state.ts'

withDefaults(defineProps<{ tone: StatusTone; label: string }>(), { tone: 'neutral' })
</script>

<template>
  <span class="status-pill" :class="`tone-${tone}`">
    <span class="status-dot" aria-hidden="true"></span>
    <span>{{ label }}</span>
  </span>
</template>
