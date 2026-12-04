<script setup>
import { computed, onBeforeUnmount, onMounted, ref, toRaw, watch } from 'vue';
import { useRoute } from 'vue-router';
import { useI18n } from 'vue-i18n';
import JrcContactCenterAPI from 'dashboard/api/jrcContactCenter';

const { t } = useI18n();
const route = useRoute();
const accountId = computed(() => route.params.accountId);
const frame = ref(null);
const container = ref(null);
const documentHtml = ref('');
const configured = ref(null);
const failed = ref(false);
const expanded = ref(false);
const mode = ref('last_hour');
const start = ref('');
const end = ref('');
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
  const selection = { mode: mode.value };
  invalidWindow.value = false;
  if (mode.value === 'fixed') {
    const begin = new Date(`${start.value}:00-03:00`);
    const finish = new Date(`${end.value}:00-03:00`);
    if (
      !Number.isFinite(begin.getTime()) ||
      !Number.isFinite(finish.getTime()) ||
      finish <= begin ||
      finish - begin > 7 * 86400000 ||
      finish > Date.now() + 60000
    ) {
      invalidWindow.value = true;
      return;
    }
    selection.start = begin.toISOString();
    selection.end = finish.toISOString();
  }
  applied.value = selection;
}

function receiveMessage(event) {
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
  if (event.data?.type === 'hoya-ready') {
    ready = true;
    sendSnapshot();
  }
  if (event.data?.type === 'hoya-display') {
    expanded.value = event.data.tv === true;
  }
}

function onFrameLoad() {
  ready = true;
  sendSnapshot();
}

function leaveTv() {
  expanded.value = false;
  frame.value?.contentWindow.postMessage(
    { type: 'hoya-display', tv: false },
    '*'
  );
}

async function fullscreen() {
  expanded.value = true;
  frame.value?.contentWindow.postMessage(
    { type: 'hoya-display', tv: true },
    '*'
  );
  if (document.fullscreenEnabled) await container.value?.requestFullscreen?.();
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
    class="flex min-h-full flex-col bg-n-background"
    :class="expanded ? 'fixed inset-0 z-[100] h-dvh' : 'h-full'"
  >
    <form
      class="flex shrink-0 flex-wrap items-end gap-3 border-b border-n-weak bg-n-solid-2 p-3 text-xs text-n-slate-12"
      @submit.prevent="applyWindow"
    >
      <h2 class="my-auto font-bold">
        {{ t('JRC_CONTACT_CENTER.MONITOR_TV.TITLE') }}
      </h2>
      <label class="flex flex-col gap-1">
        {{ t('JRC_CONTACT_CENTER.MONITOR_TV.PERIOD') }}
        <select
          v-model="mode"
          class="rounded border border-n-weak bg-n-solid-1 p-2"
        >
          <option value="last_hour">
            {{ t('JRC_CONTACT_CENTER.MONITOR_TV.LAST_HOUR') }}
          </option>
          <option value="today">
            {{ t('JRC_CONTACT_CENTER.MONITOR_TV.TODAY') }}
          </option>
          <option value="fixed">
            {{ t('JRC_CONTACT_CENTER.MONITOR_TV.FIXED') }}
          </option>
        </select>
      </label>
      <template v-if="mode === 'fixed'">
        <label class="flex flex-col gap-1">
          {{ t('JRC_CONTACT_CENTER.MONITOR_TV.START') }}
          <input
            v-model="start"
            type="datetime-local"
            required
            class="rounded border border-n-weak bg-n-solid-1 p-2"
          />
        </label>
        <label class="flex flex-col gap-1">
          {{ t('JRC_CONTACT_CENTER.MONITOR_TV.END') }}
          <input
            v-model="end"
            type="datetime-local"
            required
            class="rounded border border-n-weak bg-n-solid-1 p-2"
          />
        </label>
      </template>
      <button
        type="submit"
        class="rounded-lg bg-n-blue-9 px-3 py-2 font-semibold text-white"
      >
        {{ t('JRC_CONTACT_CENTER.MONITOR_TV.APPLY') }}
      </button>
      <button
        type="button"
        class="ml-auto rounded-lg border border-n-weak px-3 py-2"
        @click="fullscreen"
      >
        {{ t('JRC_CONTACT_CENTER.MONITOR_TV.FULLSCREEN') }}
      </button>
      <button
        v-if="expanded"
        type="button"
        class="rounded-lg border border-n-weak px-3 py-2"
        @click="leaveTv"
      >
        {{ t('JRC_CONTACT_CENTER.MONITOR_TV.CLOSE_TV') }}
      </button>
    </form>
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
