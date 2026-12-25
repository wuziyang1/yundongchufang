/* 同一标签页共享最近的问答，档案或留档版本变化后清空。 */
(() => {
  const key = 'exercise.report.qa.v1';

  function label(focus) {
    return [focus.indicator, focus.week && '第 ' + focus.week + ' 周', focus.day,
      focus.exercise, focus.target].filter(Boolean).join(' · ');
  }

  function choice(action, text) {
    return { action, text };
  }

  window.QaPanel = {
    props: { student: String, page: String, week: Number },
    data() {
      return { context: null, focus: {}, excerpt: '', messages: [], draft: '', streaming: '', pendingSteps: [], status: '', error: '', request: null };
    },
    computed: {
      endpoint() { return './api/v1/qa/' + encodeURIComponent(this.student); },
      subject() { return label(this.focus); },
      reference() { return [this.subject, this.excerpt].filter(Boolean).join(' · '); },
      suggestions() {
        if (this.focus.exercise) return [choice('exercise_detail', '这个动作怎么做？'), choice('exercise_safety', '这个动作有哪些注意事项？')];
        if (this.focus.day) return [choice('day_plan', '这天练什么？'), choice('day_duration', '这天总共多久？')];
        if (this.focus.week) return [choice('week_plan', '这周练什么？'), choice('week_reason', '为什么这样安排？')];
        if (this.focus.indicator) {
          const choices = [choice('indicator_score', '这个分数怎么算的？')];
          if (this.context?.prescription) choices.push(choice('personal_advice', '我可以练什么？'));
          else if (!this.context?.offline && !this.context?.screening) {
            choices.push(this.context.rag_enabled ? choice('personal_advice', '我可以练什么？') :
              choice('indicator_impact', '这项成绩对我的画像有什么影响？'));
          }
          return choices;
        }
        const options = [];
        if (this.context?.profile) options.push(choice('profile_summary', '我的画像有哪些优势和短板？'));
        if (this.context?.prescription) options.push(choice('prescription_summary', '我的处方有哪些训练目标？'));
        return options.length || this.context?.offline ? options : [choice(null, '慢跑需要注意什么？')];
      },
    },
    watch: {
      student() { this.close(); this.reset(); this.context = null; },
    },
    mounted() {
      const params = new URLSearchParams(location.search);
      if (params.get('qa') === '1') {
        const week = Number(params.get('week'));
        if (week >= 1 && week <= 4) this.$emit('week-change', week);
        params.delete('qa');
        params.delete('week');
        history.replaceState(null, '', '?' + params);
        this.open();
      }
    },
    beforeUnmount() { this.request?.abort(); },
    methods: {
      upsertStep(step) {
        const idx = this.pendingSteps.findIndex(s => s.id === step.id);
        if (idx >= 0) this.pendingSteps.splice(idx, 1, step);
        else this.pendingSteps.push(step);
      },
      stepSummary(steps) {
        const total = steps.reduce((acc, s) => acc + (s.ms || 0), 0);
        const sec = total >= 1000 ? (total / 1000).toFixed(1) + 's' : total + 'ms';
        return `已完成 ${steps.length} 个步骤` + (total ? ` · 共 ${sec}` : '');
      },
      badgeOf(text) {
        const match = text.match(/^(通用说明 · 未引用专业资料(?:（[^）]+）)?)\n+/);
        return match ? match[1] : '';
      },
      bodyOf(text) {
        return text.replace(/^(通用说明 · 未引用专业资料(?:（[^）]+）)?)\n+/, '');
      },
      answerParts(text) {
        const cleaned = this.bodyOf(text)
          .replace(/^\s{0,3}#{1,6}[ \t]+/gm, '')
          .replace(/^[ \t]*[-*+][ \t]+/gm, '• ');
        return cleaned.split(/(\*\*[^*\n]+\*\*|__[^_\n]+__)/g).map((part, i) => ({
          text: i % 2 ? part.slice(2, -2) : part,
          bold: i % 2 !== 0,
        }));
      },
      reset() {
        this.messages = [];
        this.focus = {};
        this.excerpt = '';
        this.draft = '';
        this.error = '';
        try { sessionStorage.removeItem(key); } catch {}
      },
      persist() {
        try {
          sessionStorage.setItem(key, JSON.stringify({
            revision: this.context.revision, messages: this.messages.slice(-12), focus: this.focus, excerpt: this.excerpt,
          }));
        } catch { /* 禁用浏览器存储时保留本页对话 */ }
      },
      scroll() {
        this.$nextTick(() => {
          const list = this.$refs.list;
          if (list) list.scrollTop = list.scrollHeight;
        });
      },
      close() {
        this.request?.abort();
        this.request = null;
        this.status = '';
        this.$refs.dialog.close();
      },
      async open(focus, excerpt = '') {
        this.request?.abort();
        const controller = new AbortController();
        this.request = controller;
        this.status = '正在核对报告…';
        this.error = '';
        this.$refs.dialog.showModal();
        const old = this.context;
        this.context = null;
        try {
          const res = await fetch(this.endpoint + '/context', { signal: controller.signal, cache: 'no-store' });
          if (!res.ok) throw new Error('暂时无法读取报告，请关闭后重试。');
          const ctx = await res.json();
          if (controller.signal.aborted) return;
          let saved;
          try { saved = JSON.parse(sessionStorage.getItem(key)); } catch {}
          if (old?.revision !== ctx.revision) {
            this.reset();
            if (saved?.revision === ctx.revision) {
              this.messages = saved.messages;
              this.focus = saved.focus;
              this.excerpt = saved.excerpt || '';
            }
          }
          this.context = ctx;
          if (focus) {
            this.focus = focus;
            this.excerpt = excerpt;
          }
          else if (!this.subject && this.week && ctx.prescription) this.focus = { week: this.week };
          this.persist();
          this.scroll();
        } catch (err) {
          if (!controller.signal.aborted) this.error = err.message;
        } finally {
          if (this.request === controller) {
            this.streaming = '';
            this.pendingSteps = [];
            this.status = '';
            this.request = null;
            this.$nextTick(() => this.$refs.input?.focus());
          }
        }
      },
      go(source) {
        if (source.week) this.$emit('week-change', source.week);
        if (source.week || source.indicator) {
          this.focus = source.week ? { week: source.week, day: source.day || '' } : { indicator: source.indicator };
          this.excerpt = source.text.split('\n')[0];
          this.persist();
        }
        const page = source.kind === 'profile' ? 'profile' : 'report';
        if (page !== this.page) {
          const params = new URLSearchParams({ id: this.student, qa: '1' });
          if (source.week) params.set('week', source.week);
          location.assign('./' + page + '?' + params);
          return;
        }
        this.close();
        this.$nextTick(() => {
          const target = source.day ? source.week + '-' + source.day : source.indicator || String(source.week || '');
          const nodes = Array.from(document.querySelectorAll('[data-qa-anchor]'));
          const node = nodes.find(el => el.dataset.qaAnchor.split('|').includes(target));
          if (node && target) node.scrollIntoView({ block: 'center', behavior: 'smooth' });
        });
      },
      async send(value, quickAction = null) {
        const text = value.trim();
        if (!text || this.request || !this.context) return;
        const controller = new AbortController();
        this.request = controller;
        this.error = '';
        this.streaming = '';
        this.pendingSteps = [];
        this.status = '正在读取…';
        const history = this.messages.slice(-6).map(m => ({
          role: m.role, content: [m.reference && '引用 · ' + m.reference, m.text].filter(Boolean).join('\n').slice(0, 1500),
        }));
        this.messages.push({ role: 'user', text, reference: this.reference });
        if (!quickAction) this.draft = '';
        this.scroll();
        let complete = false;
        try {
          const res = await fetch(this.endpoint + '/chat', {
            method: 'POST', signal: controller.signal,
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ question: text, revision: this.context.revision, history, focus: this.focus, quick_action: quickAction }),
          });
          if (res.status === 409) throw new Error('报告已更新，请刷新页面后重新提问。');
          if (res.status === 429) throw new Error('提问频繁，请稍后重试。');
          if (!res.ok) throw new Error('发送失败，请检查问题或稍后重试。');
          const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
          let buf = '';
          while (!complete) {
            const { done, value } = await reader.read();
            if (controller.signal.aborted) return;
            if (done) throw new Error('连接中断，请重新发送。');
            buf += value;
            const lines = buf.split('\n');
            buf = lines.pop();
            for (const line of lines) {
              if (!line.trim()) continue;
              const event = JSON.parse(line);
              if (event.type === 'status') this.status = event.text;
              if (event.type === 'step') {
                this.status = '';
                this.upsertStep(event);
                this.scroll();
                continue;
              }
              if (event.type === 'delta') {
                this.status = '';
                this.streaming += event.text;
                this.scroll();
                continue;
              }
              if (event.type !== 'end') continue;
              this.streaming = '';
              if (['error', 'stale'].includes(event.mode)) throw new Error(event.text);
              const steps = this.pendingSteps.slice();
              this.pendingSteps = [];
              this.messages.push({ role: 'assistant', ...event, steps });
              if (!this.subject && label(event.focus)) this.focus = event.focus;
              complete = true;
              this.persist();
              break;
            }
          }
        } catch (err) {
          if (!controller.signal.aborted) this.error = err.message;
        } finally {
          if (!complete && this.messages.at(-1)?.role === 'user' && this.messages.at(-1).text === text) {
            this.messages.pop();
            if (!quickAction) this.draft = text;
          }
          if (this.request === controller) {
            this.streaming = '';
            this.pendingSteps = [];
            this.status = '';
            this.request = null;
            this.scroll();
            this.$nextTick(() => this.$refs.input.focus());
          }
        }
      },
    },
    template: `
      <dialog class="qa" ref="dialog" aria-label="报告问答" @cancel.prevent="close">
        <div class="qa-layout">
          <header class="qa-bar">
            <div><strong>报告问答</strong>
              <small v-if="context">{{ [context.profile && '体质画像', context.prescription && '运动处方'].filter(Boolean).join(' · ') || '健康知识' }}</small>
            </div>
            <button :disabled="!!request" @click="reset">新对话</button>
            <button class="qa-close" aria-label="关闭问答" @click="close">×</button>
          </header>
          <div v-if="context?.offline" class="qa-offline">离线查阅 · 仅显示已有报告记录</div>
          <div v-else-if="context && !context.rag_enabled" class="qa-offline">可解读报告或提问通用知识 · 知识库检索未开启</div>
          <section class="qa-list" ref="list" aria-live="polite">
            <template v-if="context">
              <div v-if="!messages.length" class="qa-welcome">
                <strong>{{ subject ? '想了解这一项的哪部分？' : '想了解报告中的哪一项？' }}</strong>
                <p v-if="suggestions.length">点选下方问题，或直接输入你的问题。</p>
                <p v-else>当前没有已生成的报告可供查阅。</p>
              </div>
              <article v-for="(m, i) in messages" :key="i" :class="'qa-' + m.role">
                <template v-if="m.role === 'assistant'">
                  <details v-if="m.steps?.length" class="qa-steps-box">
                    <summary>{{ stepSummary(m.steps) }}</summary>
                    <ul class="qa-steps">
                      <li v-for="s in m.steps" :key="s.id" :class="'is-' + s.state">
                        <span class="qa-step-icon">{{ s.state === 'done' ? '✓' : s.state === 'error' ? '✕' : '⟳' }}</span>
                        <span class="qa-step-label">{{ s.label }}</span>
                        <span v-if="s.ms != null" class="qa-step-ms">{{ s.ms >= 1000 ? (s.ms / 1000).toFixed(1) + 's' : s.ms + 'ms' }}</span>
                      </li>
                    </ul>
                  </details>
                  <span v-if="badgeOf(m.text)" class="qa-badge">{{ badgeOf(m.text) }}</span>
                  <div class="qa-text"><template v-for="(part, j) in answerParts(m.text)" :key="j"><strong v-if="part.bold">{{ part.text }}</strong><template v-else>{{ part.text }}</template></template></div>
                </template>
                <div v-else>
                  <blockquote v-if="m.reference" class="qa-quote">{{ m.reference }}</blockquote>
                  <div class="qa-text">{{ m.text }}</div>
                </div>
                <details v-for="(src, n) in m.sources" :key="n">
                  <summary>[{{ n + 1 }}] {{ src.label }}</summary>
                  <div class="qa-text">{{ src.text }}</div>
                  <button v-if="src.kind !== 'knowledge'" :disabled="!!request" @click="go(src)">
                    {{ src.kind === 'profile' ? '查看画像' : '查看处方' }} ↗
                  </button>
                </details>
                <small v-if="m.disclaimer">{{ m.disclaimer }}</small>
              </article>
            </template>
            <article v-if="pendingSteps.length || streaming" class="qa-assistant">
              <ul v-if="pendingSteps.length" class="qa-steps">
                <li v-for="s in pendingSteps" :key="s.id" :class="'is-' + s.state">
                  <span class="qa-step-icon">{{ s.state === 'done' ? '✓' : s.state === 'error' ? '✕' : '⟳' }}</span>
                  <span class="qa-step-label">{{ s.label }}</span>
                  <span v-if="s.ms != null" class="qa-step-ms">{{ s.ms >= 1000 ? (s.ms / 1000).toFixed(1) + 's' : s.ms + 'ms' }}</span>
                </li>
              </ul>
              <div v-if="streaming" class="qa-text">{{ streaming }}</div>
            </article>
            <p v-if="status">{{ status }}</p>
          </section>
          <footer>
            <p class="qa-error" v-if="error" role="alert">{{ error }}</p>
            <div class="qa-options" v-if="context">
              <button v-for="q in suggestions" :key="q.text" :disabled="!!request" @click="send(q.text, q.action)">{{ q.text }}</button>
            </div>
            <form @submit.prevent="send(draft)">
              <div v-if="reference" class="qa-reference">
                <blockquote class="qa-quote">{{ reference }}</blockquote>
                <button type="button" aria-label="移除引用" :disabled="!!request" @click="focus = {}; excerpt = ''; persist(); $refs.input.focus()">×</button>
              </div>
              <textarea ref="input" rows="2" placeholder="输入问题…" aria-label="你的问题"
                v-model="draft" maxlength="500" :disabled="!context || !!request"
                @keydown.enter="e => { if (!e.shiftKey && !e.isComposing) { e.preventDefault(); send(draft) } }"></textarea>
              <button type="submit" :disabled="!context || !!request || !draft.trim()">发送</button>
            </form>
          </footer>
        </div>
      </dialog>`,
  };
})();
