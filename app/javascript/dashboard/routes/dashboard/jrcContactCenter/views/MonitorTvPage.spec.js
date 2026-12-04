import { flushPromises, mount } from '@vue/test-utils';
import { isProxy } from 'vue';
import MonitorTvPage from './MonitorTvPage.vue';
import API from 'dashboard/api/jrcContactCenter';

vi.mock('vue-router', () => ({
  useRoute: () => ({ params: { accountId: '1' } }),
  useRouter: () => ({ push: vi.fn() }),
}));
vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: key => key }) }));
vi.mock('dashboard/api/jrcContactCenter', () => ({
  default: { monitorTv: vi.fn(), monitorTvDocument: vi.fn() },
}));

const snapshot = version => ({
  version,
  groups: {
    live: {
      sources: Object.fromEntries(
        ['agents', 'users', 'queues'].map(name => [
          name,
          { last_success_at: new Date().toISOString() },
        ])
      ),
    },
  },
  data: { agents: [], queues: [] },
});

describe('HOYA monitor inside authenticated JRC', () => {
  let wrapper;
  beforeEach(() => {
    vi.useFakeTimers();
    API.monitorTvDocument.mockResolvedValue({
      data: { html: '<html><body>V7</body></html>' },
    });
    API.monitorTv.mockResolvedValue({
      data: { configured: true, snapshot: snapshot('one') },
    });
  });
  afterEach(() => {
    wrapper?.unmount();
    document.body.innerHTML = '';
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    vi.useRealTimers();
  });

  it('polls the authenticated API and keeps the same iframe document during updates', async () => {
    wrapper = mount(MonitorTvPage, { attachTo: document.body });
    await flushPromises();
    const frame = wrapper.get('iframe').element;
    API.monitorTv.mockResolvedValue({
      data: { configured: true, snapshot: snapshot('two') },
    });
    await vi.advanceTimersByTimeAsync(5000);
    await flushPromises();
    expect(API.monitorTv).toHaveBeenCalledTimes(2);
    expect(API.monitorTvDocument).toHaveBeenCalledTimes(1);
    expect(wrapper.get('iframe').element).toBe(frame);
    expect(wrapper.get('iframe').attributes('sandbox')).not.toContain(
      'allow-same-origin'
    );
  });

  it('preserves the last display when transport fails and retries', async () => {
    wrapper = mount(MonitorTvPage, { attachTo: document.body });
    await flushPromises();
    const frame = wrapper.get('iframe').element;
    API.monitorTv.mockRejectedValueOnce({ response: { status: 503 } });
    await vi.advanceTimersByTimeAsync(5000);
    await flushPromises();
    expect(wrapper.get('[role="alert"]').text()).toContain('FAILED');
    expect(wrapper.get('iframe').element).toBe(frame);
    await vi.advanceTimersByTimeAsync(5000);
    await flushPromises();
    expect(wrapper.find('[role="alert"]').exists()).toBe(false);
  });

  it('clears sensitive data and stops polling if account permission is revoked', async () => {
    wrapper = mount(MonitorTvPage, { attachTo: document.body });
    await flushPromises();
    API.monitorTv.mockRejectedValue({ response: { status: 403 } });
    await vi.advanceTimersByTimeAsync(5000);
    await flushPromises();
    expect(wrapper.find('iframe').exists()).toBe(false);
    await vi.advanceTimersByTimeAsync(15000);
    expect(API.monitorTv).toHaveBeenCalledTimes(2);
  });

  it('keeps source credentials and JRC authentication outside the iframe', async () => {
    wrapper = mount(MonitorTvPage, { attachTo: document.body });
    await flushPromises();
    const frame = wrapper.get('iframe').element;
    const deliver = vi.spyOn(frame.contentWindow, 'postMessage');
    await wrapper.get('iframe').trigger('load');
    const message = deliver.mock.calls.at(-1)[0];
    expect(isProxy(message.snapshot)).toBe(false);
    expect(() => structuredClone(message)).not.toThrow();
    expect(wrapper.get('iframe').attributes('srcdoc')).toBe(
      '<html><body>V7</body></html>'
    );
    expect(API.monitorTv).toHaveBeenCalledWith('1', { mode: 'last_hour' });
  });

  it('downloads CSV only when the message comes from this account iframe', async () => {
    wrapper = mount(MonitorTvPage, { attachTo: document.body });
    await flushPromises();
    const create = vi.fn(() => 'blob:local-test');
    const NativeURL = URL;
    vi.stubGlobal(
      'URL',
      class extends NativeURL {
        static createObjectURL = create;

        static revokeObjectURL = vi.fn();
      }
    );
    const click = vi
      .spyOn(HTMLAnchorElement.prototype, 'click')
      .mockImplementation(() => {});
    const data = {
      type: 'hoya-download',
      text: '"Header"\r\n"Value"',
      filename: 'HOYA_test.csv',
    };
    window.dispatchEvent(new MessageEvent('message', { source: window, data }));
    expect(click).not.toHaveBeenCalled();
    window.dispatchEvent(
      new MessageEvent('message', {
        source: wrapper.get('iframe').element.contentWindow,
        data,
      })
    );
    expect(click).toHaveBeenCalledTimes(1);
    expect(click.mock.contexts[0].download).toBe('HOYA_test.csv');
    expect(create).toHaveBeenCalledTimes(1);
  });

  it('expands TV even when native browser fullscreen is unavailable', async () => {
    wrapper = mount(MonitorTvPage, { attachTo: document.body });
    await flushPromises();
    expect(wrapper.find('header').exists()).toBe(false);
    const data = { type: 'hoya-fullscreen' };
    window.dispatchEvent(new MessageEvent('message', { source: window, data }));
    await flushPromises();
    expect(wrapper.get('section').classes()).not.toContain('h-dvh');
    window.dispatchEvent(
      new MessageEvent('message', {
        source: wrapper.get('iframe').element.contentWindow,
        data,
      })
    );
    await flushPromises();
    expect(wrapper.get('section').classes()).toContain('h-dvh');
    expect(wrapper.get('section').classes()).toContain('fixed');
  });
  it('opens as a dialog and accepts only the two supported periods from its own frame', async () => {
    wrapper = mount(MonitorTvPage, { attachTo: document.body });
    await flushPromises();
    expect(wrapper.attributes('role')).toBe('dialog');
    expect(wrapper.find('input[type="datetime-local"]').exists()).toBe(false);
    const frame = wrapper.get('iframe').element;
    API.monitorTv.mockClear();
    window.dispatchEvent(
      new MessageEvent('message', {
        source: frame.contentWindow,
        data: { type: 'hoya-period', mode: 'today' },
      })
    );
    await flushPromises();
    expect(API.monitorTv).toHaveBeenCalledWith('1', { mode: 'today' });
    API.monitorTv.mockClear();
    window.dispatchEvent(
      new MessageEvent('message', {
        source: frame.contentWindow,
        data: { type: 'hoya-period', mode: 'fixed' },
      })
    );
    await flushPromises();
    expect(API.monitorTv).not.toHaveBeenCalled();
  });
});
