import type { UpdateState } from './target';
import { latest, type Update } from './updates';
import { prepare } from './install';

export class UpdateController {
  state: UpdateState = { phase: 'idle' };
  private offered?: Update;
  private deferred?: string;
  private checking?: Promise<void>;
  private manual = false;
  private transfer?: AbortController;
  private pending?: Promise<void>;
  private ready?: Awaited<ReturnType<typeof prepare>>;
  private closed = false;

  constructor(
    private version: string,
    private notify: (state: UpdateState) => void,
    private idle: () => boolean,
    private restart: () => void,
    private lookup = latest,
    private stage = prepare,
  ) {}

  private show(state: UpdateState) {
    this.state = state;
    if (!this.closed) this.notify(state);
  }

  check(manual = false) {
    if (this.closed || this.transfer || this.ready || this.state.phase === 'installing') return;
    if (manual) {
      this.manual = true;
      this.show({ phase: 'checking' });
    }
    if (!this.checking) this.checking = this.lookup(this.version).then(update => {
      if (!update) {
        this.offered = undefined;
        this.show({ phase: this.manual ? 'current' : 'idle' });
      } else if (this.manual || update.version !== this.deferred) {
        this.offered = update;
        this.show({ phase: 'available', version: update.version, prerelease: update.prerelease });
      }
    }).catch(() => {
      if (this.manual) this.show({ phase: 'error' });
    }).finally(() => {
      this.manual = false;
      this.checking = undefined;
    });
    return this.checking;
  }

  later() {
    if (this.state.phase === 'installing') return;
    this.deferred = this.offered?.version;
    this.transfer?.abort();
    void this.ready?.discard().catch(() => {});
    this.ready = undefined;
    this.show({ phase: 'idle' });
  }

  update() {
    if (this.closed || !this.offered || this.transfer || this.state.phase !== 'available') return;
    const controller = this.transfer = new AbortController();
    this.show({ phase: 'downloading', percent: 0 });
    this.pending = this.stage(this.offered, controller.signal, percent => {
      if (!controller.signal.aborted) this.show({ phase: 'downloading', percent });
    }).then(async staged => {
      if (controller.signal.aborted) return staged.discard();
      this.ready = staged;
      this.show({ phase: 'ready' });
      await this.resume();
    }).catch(() => {
      if (!controller.signal.aborted) this.show({ phase: 'error' });
    }).finally(() => {
      this.transfer = undefined;
      this.pending = undefined;
    });
    return this.pending;
  }

  async resume() {
    if (!this.ready || this.closed || !this.idle()) return;
    const staged = this.ready;
    this.ready = undefined;
    this.show({ phase: 'installing' });
    try {
      await staged.install();
      this.restart();
    } catch {
      this.show({ phase: 'error' });
      await staged.discard().catch(() => {});
    }
  }

  close() {
    this.closed = true;
    this.transfer?.abort();
    return this.ready?.discard() ?? this.pending;
  }
}
