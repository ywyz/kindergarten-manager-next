<script setup lang="ts">
/**
 * About / copyright notice shown on the settings About page.
 *
 * The two full-text disclosures come from the canonical repository files at
 * build time (`?raw`), so the packaged application keeps working offline and
 * cannot silently drift from LICENSE / THIRD_PARTY_NOTICES.md.
 */
import { computed } from 'vue'
import licenseText from '../../../../LICENSE?raw'
import thirdPartyNotices from '../../../../THIRD_PARTY_NOTICES.md?raw'

const props = defineProps<{
  version?: string
  channel?: string
}>()

const title = computed(() => {
  const installed = props.channel === 'preview'
    ? '幼儿园信息管理系统（预览版）'
    : '幼儿园信息管理系统'
  const version = (props.version ?? '').trim().replace(/^v/i, '')
  return version ? `${installed} v${version}` : installed
})
</script>

<template>
  <div class="about-legal" data-d1="settings-legal-notices">
    <h3 class="about-title" data-d1="settings-app-title">{{ title }}</h3>
    <p class="about-copyright">Copyright © 2026 ywyz</p>

    <h4>版权与许可</h4>
    <p>
      本项目的原创代码和文档采用 MIT 许可证。你可以依照许可证使用、复制、修改和分发本软件。分发本软件的副本或实质性部分时，请保留版权声明和许可声明。第三方组件和资源适用各自的许可条款。教师录入的幼儿记录、照片及其他教学资料不属于本软件的开源许可范围。
    </p>

    <h4>免责声明</h4>
    <p>
      本软件按现状提供。在适用法律允许的范围内，作者和版权人不作任何明示或默示的保证，包括对适销性、特定用途适用性或不侵权的保证，也不对因使用本软件而产生的索赔、损害或其他责任承担责任。
    </p>
    <p>
      软件生成的教学建议和 AI 草稿可能出现错误或遗漏。请教师结合实际观察核对内容后再采用，并定期备份重要记录。
    </p>

    <details class="legal-disclosure" data-d1="settings-legal-license">
      <summary id="settings-legal-license-summary" class="legal-summary">
        MIT 许可证全文
      </summary>
      <div
        class="legal-document"
        role="region"
        aria-labelledby="settings-legal-license-summary"
      >
        <pre class="legal-text" tabindex="0">{{ licenseText }}</pre>
      </div>
    </details>

    <details class="legal-disclosure" data-d1="settings-legal-third-party">
      <summary id="settings-legal-third-party-summary" class="legal-summary">
        第三方组件与资源说明
      </summary>
      <div
        class="legal-document"
        role="region"
        aria-labelledby="settings-legal-third-party-summary"
      >
        <pre class="legal-text" tabindex="0">{{ thirdPartyNotices }}</pre>
      </div>
    </details>
  </div>
</template>

<style scoped>
.about-legal {
  display: flex;
  flex-direction: column;
  gap: 8px;
  line-height: 1.7;
}
.about-title {
  margin: 0;
  font-size: 1.1rem;
}
.about-copyright {
  margin: 0 0 4px;
  color: var(--kgm-muted);
}
.about-legal h4 {
  margin: 8px 0 0;
  font-size: 0.95rem;
}
.about-legal p {
  margin: 0;
}
.legal-disclosure {
  margin-top: 8px;
  border: 1px solid var(--kgm-border);
  border-radius: 8px;
}
.legal-summary {
  cursor: pointer;
  padding: 10px 12px;
  font-weight: 600;
}
.legal-summary:focus-visible {
  outline: 2px solid var(--kgm-focus);
  outline-offset: 2px;
  border-radius: 6px;
}
.legal-document {
  padding: 0 12px 12px;
}
.legal-text {
  max-height: 420px;
  margin: 0;
  padding: 12px;
  overflow: auto;
  overscroll-behavior: contain;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  user-select: text;
  border: 1px solid var(--kgm-border);
  border-radius: 8px;
  background: var(--kgm-bg);
  color: var(--kgm-text);
  font-family: "Cascadia Mono", Consolas, "Microsoft YaHei", monospace;
  font-size: 0.8rem;
  line-height: 1.55;
}
.legal-text:focus-visible {
  outline: 2px solid var(--kgm-focus);
  outline-offset: 2px;
}
</style>
