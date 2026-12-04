<script setup>
import { computed, onBeforeUnmount, onMounted, ref, toRaw, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { useI18n } from 'vue-i18n';
import JrcContactCenterAPI from 'dashboard/api/jrcContactCenter';

const { t } = useI18n();
const route = useRoute();
const router = useRouter();
const accountId = computed(() => route.params.accountId);
const frame = ref(null);
const container = ref(null);
const documentHtml = ref('');
const configured = ref(null);
const failed = ref(false);
const expanded = ref(false);
const mode = ref('last_hour');
const applied = ref({ mode: 'last_hour' });
const snapshot = ref(null);
const invalidWindow = ref(false);
const collectionFailed = computed(() =>
  Object.values(snapshot.value?.groups || {}).some(group => group.error)
);
let generation = 0;
let timer;
let stopped = false;
let ready = false;

const hasData = computed(() =>
  ['agents', 'users', 'queues'].every(
    name => snapshot.value?.groups?.live?.sources?.[name]?.last_success_at
  )
);

function sendSnapshot() {
  if (ready && frame.value && snapshot.value) {
    frame.value.contentWindow.postMessage(
      { type: 'hoya-snapshot', snapshot: toRaw(snapshot.value) },
      '*'
    );
  }
}

async function poll(version) {
  try {
    const { data } = await JrcContactCenterAPI.monitorTv(
      accountId.value,
      applied.value
    );
    if (stopped || version !== generation) return;
    configured.value = data.configured;
    snapshot.value = data.snapshot || null;
    failed.value = false;
    invalidWindow.value = false;
    sendSnapshot();
  } catch (error) {
    if (stopped || version !== generation) return;
    if ([401, 403, 404].includes(error.response?.status)) {
      documentHtml.value = '';
      snapshot.value = null;
      stopped = true;
    }
    failed.value = true;
    invalidWindow.value = error.response?.status === 422;
  } finally {
    if (!stopped && version === generation) {
      timer = setTimeout(() => poll(version), 5000);
    }
  }
}

function applyWindow() {
  invalidWindow.value = false;
  applied.value = { mode: mode.value };
}

function receiveFrameMessage(event) {
  if (event.source !== frame.value?.contentWindow) return;
  if (event.data?.type === 'hoya-download') {
    const { text, filename } = event.data;
    if (typeof text !== 'string' || text.length > 10000000) return;
    const name = String(filename || 'HOYA.csv').replace(
      /[^a-zA-Z0-9_.-]/g,
      '_'
    );
    if (!name.endsWith('.csv')) return;
    const url = URL.createObjectURL(
      new Blob(['\uFEFF' + text], { type: 'text/csv;charset=utf-8;' })
    );
    const link = document.createElement('a');
    link.href = url;
    link.download = name;
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  if (
    event.data?.type === 'hoya-period' &&
    ['last_hour', 'today'].includes(event.data.mode)
  ) {
    mode.value = event.data.mode;
    applyWindow();
  }
  if (event.data?.type === 'hoya-ready') {
    ready = true;
    sendSnapshot();
  }
}

function onFrameLoad() {
  ready = true;
  sendSnapshot();
}

function syncDisplayMode(tv) {
  expanded.value = tv;
  if (!tv && document.fullscreenElement === container.value) {
    document.exitFullscreen?.();
  }
}

function leaveTv() {
  syncDisplayMode(false);
  frame.value?.contentWindow.postMessage(
    { type: 'hoya-display', tv: false },
    '*'
  );
}

function closeMonitor() {
  router.push({
    name: 'jrc_contact_center_cockpit',
    params: { accountId: accountId.value },
  });
}

async function fullscreen() {
  expanded.value = true;
  frame.value?.contentWindow.postMessage(
    { type: 'hoya-display', tv: true },
    '*'
  );
  if (document.fullscreenEnabled) await container.value?.requestFullscreen?.();
}

function receiveMessage(event) {
  if (event.source !== frame.value?.contentWindow) return;
  if (event.data?.type === 'hoya-close') closeMonitor();
  else if (event.data?.type === 'hoya-fullscreen') fullscreen();
  else if (event.data?.type === 'hoya-display') {
    syncDisplayMode(event.data.tv === true);
  } else receiveFrameMessage(event);
}

watch(
  [accountId, applied],
  async (values, previous) => {
    clearTimeout(timer);
    generation += 1;
    const version = generation;
    stopped = false;
    if (previous && values[0] !== previous[0]) {
      snapshot.value = null;
      configured.value = null;
      documentHtml.value = '';
      ready = false;
    }
    if (!documentHtml.value) {
      try {
        const { data } = await JrcContactCenterAPI.monitorTvDocument(
          accountId.value
        );
        if (stopped || version !== generation) return;
        documentHtml.value = data.html;
      } catch {
        if (version === generation) failed.value = true;
        return;
      }
    }
    await poll(version);
  },
  { immediate: true }
);

onMounted(() => window.addEventListener('message', receiveMessage));
onBeforeUnmount(() => {
  stopped = true;
  generation += 1;
  clearTimeout(timer);
  window.removeEventListener('message', receiveMessage);
});
</script>

<template>
  <section
    ref="container"
    role="dialog"
    aria-modal="true"
    :aria-label="t('JRC_CONTACT_CENTER.MONITOR_TV.TITLE')"
    class="fixed z-[100] flex flex-col overflow-hidden rounded-xl bg-n-background shadow-2xl ring-1 ring-n-weak"
    :class="
      expanded
        ? 'fixed inset-0 z-[100] h-dvh'
        : 'inset-3 h-[calc(100dvh-1.5rem)]'
    "
  >
    <header
      v-if="!documentHtml || !hasData"
      class="flex shrink-0 items-center gap-2 border-b border-n-weak bg-n-solid-2 px-3 py-2 text-xs text-n-slate-12"
    >
      <h2 class="mr-auto font-bold">
        {{ t('JRC_CONTACT_CENTER.MONITOR_TV.TITLE') }}
      </h2>
      <button
        type="button"
        class="rounded-lg border border-n-weak px-3 py-1.5"
        @click="fullscreen"
      >
        {{ t('JRC_CONTACT_CENTER.MONITOR_TV.FULLSCREEN') }}
      </button>
      <button
        v-if="expanded"
        type="button"
        class="rounded-lg border border-n-weak px-3 py-1.5"
        @click="leaveTv"
      >
        {{ t('JRC_CONTACT_CENTER.MONITOR_TV.CLOSE_TV') }}
      </button>
      <button
        type="button"
        class="rounded-lg bg-n-blue-9 px-3 py-1.5 font-semibold text-white"
        @click="closeMonitor"
      >
        {{ t('JRC_CONTACT_CENTER.MONITOR_TV.CLOSE') }}
      </button>
    </header>
    <p
      v-if="invalidWindow"
      role="alert"
      class="bg-amber-50 p-3 text-xs text-amber-900"
    >
      {{ t('JRC_CONTACT_CENTER.MONITOR_TV.INVALID_PERIOD') }}
    </p>
    <p
      v-else-if="failed || collectionFailed"
      role="alert"
      class="bg-amber-50 p-3 text-xs text-amber-900"
    >
      {{ t('JRC_CONTACT_CENTER.MONITOR_TV.FAILED') }}
    </p>
    <p v-if="configured === false" class="p-6 text-sm text-n-slate-11">
      {{ t('JRC_CONTACT_CENTER.MONITOR_TV.NOT_CONFIGURED') }}
    </p>
    <p v-else-if="!hasData" role="status" class="p-6 text-sm text-n-slate-11">
      {{ t('JRC_CONTACT_CENTER.MONITOR_TV.WAITING') }}
    </p>
    <iframe
      v-if="documentHtml && hasData"
      ref="frame"
      :srcdoc="documentHtml"
      :title="t('JRC_CONTACT_CENTER.MONITOR_TV.TITLE')"
      sandbox="allow-scripts allow-downloads allow-modals"
      class="min-h-0 w-full flex-1 border-0"
      @load="onFrameLoad"
    />
  </section>
</template>
