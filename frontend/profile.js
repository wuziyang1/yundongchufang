const { createApp } = Vue;

const AI_TITLE = '体质画像 · 模型分析';

/* 空骨架：无数据时版式照常渲染，字段留白而非整页隐藏 */
const EMPTY_PROFILE = {
  student_id: '',
  name: '',
  generated_at: '',
  versions: {},
  basic: {},
  fitness_dimensions: [],
  overall: { level: '', summary: '', strengths: [], weaknesses: [] },
  health_focus: [],
  // 国标查表结果（S 条目）与所用知识库；知识库接入画像之前生成的留档没有这些
  assessment: [],
  assessment_notes: [],
  knowledge_base: { available: false, fingerprint: '' },
  disclaimer: '',
};

const clone = (o) => JSON.parse(JSON.stringify(o));

createApp({
  mixins: [AiPanelMixin],

  data() {
    return {
      profile: clone(EMPTY_PROFILE),
      // 这份报告是谁的：学号由首页带在地址里（?id=），档案原文用来在工具条上显示是哪名学生
      selectedId: '',
      record: null,
      // 健康筛查不通过时的结论：只影响运动处方，档案理解报告照常生成
      screening: null,
      error: '',
      loading: false,
      generating: false,
      stage: '',
      genError: '',
      refPop: null,
    };
  },

  computed: {
    /* 只有画像真正就位才算有数据：没有画像时空白版式照常降透明度，与处方报告页一致 */
    hasData() {
      return !!(this.profile && this.profile.generated_at);
    },
    /* 回首页时带上当前学生，首页据此选中同一份档案 */
    homeHref() {
      return this.selectedId ? './?id=' + encodeURIComponent(this.selectedId) : './';
    },
    /* 工具条上的标题：这份报告的学生 */
    toolbarTitle() {
      if (!this.record) return '';
      const e = this.record.physical_exam || {};
      const who = [`${e.SCHOOL_GRADE || ''}${e.XB || ''}`, e.NL ? `${e.NL}岁` : ''].filter(Boolean);
      return [this.record.name, ...who].filter(Boolean).join(' · ');
    },
    basic() { return this.profile.basic || {}; },
    dims() { return this.profile.fitness_dimensions || []; },
    overall() { return this.profile.overall || { strengths: [], weaknesses: [] }; },
    focus() { return this.profile.health_focus || []; },

    /* 国标评分条目按编号索引（S1、S2…） */
    factMap() {
      const map = {};
      (this.profile.assessment || []).forEach((a) => { map[a.id] = a; });
      return map;
    },
    bmiFact() {
      return this.factMap[this.basic.bmi_ref] || null;
    },
    /* 综合等级一行：有学年总分时带上分数 */
    overallNote() {
      const o = this.overall;
      if (!o.level) return '';
      return o.score != null ? `综合等级：${o.level} · 学年总分 ${o.score}` : `综合等级：${o.level}`;
    },
    /* 依据卡片内容：单项评分（S 条目）或学年总分的算式 */
    refCard() {
      const id = this.refPop;
      if (!id) return null;
      if (id === 'TOTAL') {
        const o = this.overall;
        return {
          id: '总分',
          title: o.score != null
            ? `学年总分 ${o.score}（标准分 ${o.standard_score} + 附加分 ${o.bonus || 0}）`
            : '学年总分：未计算',
          sub: o.score_source || '',
          level: o.level,
          badge: o.level,
          text: [o.score_basis, ...(this.profile.assessment_notes || [])].filter(Boolean).join('\n'),
        };
      }
      const a = this.factMap[id];
      if (!a) return null;
      return {
        id: a.id,
        title: `${a.name}：${this.rawText(a)}`,
        sub: a.source || '',
        level: a.level,
        badge: `${a.score} 分 · ${a.level}`,
        text: a.basis || '',
      };
    },
  },

  mounted() {
    // Esc 关闭依据卡片
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && this.refPop) this.closeRef();
    });

    // 本页由首页带学号进入：?id=学号 查看已有的档案理解报告，再带 run=1 则立即生成
    const params = new URLSearchParams(location.search);
    const id = params.get('id') || '';
    if (!id) {
      location.replace('./');
      return;
    }
    this.selectedId = id;
    if (params.has('run')) {
      // 地址里去掉 run：生成期间或之后刷新页面，载入的是留档结果，不会再生成一遍
      history.replaceState(null, '', './profile?id=' + encodeURIComponent(id));
      this.generate();
    } else {
      this.fetchRecord();
      this.load();
    }
  },

  methods: {
    fetchRecord() {
      fetch(`./api/v1/students/${this.selectedId}`)
        .then((r) => (r.ok ? r.json() : null))
        .then((rec) => { if (rec) this.record = rec; })
        .catch(() => {});
    },

    /* 载入某学生已生成的画像结果，不调用模型 */
    async load() {
      if (!this.selectedId || this.loading) return;
      this.loading = true;
      this.resetState();
      try {
        const res = await fetch(`./api/v1/pregenerated/${this.selectedId}`);
        if (res.status === 404) {
          this.error = '这名学生还没有档案理解报告，请回到首页点「生成档案理解报告」。';
          return;
        }
        if (!res.ok) {
          const body = await res.json().catch(() => ({}));
          this.error = `载入失败：${body.detail || res.status}`;
          return;
        }
        const data = await res.json();

        if (data.screening) this.screening = data.screening;
        if (data.profile) {
          this.applyProfile(data.profile);
        } else {
          this.error = '这名学生还没有档案理解报告，请回到首页点「生成档案理解报告」。';
        }
      } catch (err) {
        this.error = `载入失败：${err}`;
      } finally {
        this.loading = false;
      }
    },

    /* ---------- 实时生成（SSE） ---------- */

    /* 旧版留档没有查表字段：用空骨架补齐，模板不必逐处判空 */
    applyProfile(profile) {
      this.profile = { ...clone(EMPTY_PROFILE), ...profile };
      document.title = `${profile.name || ''}健康档案理解`;
    },

    resetState() {
      this.refPop = null;
      this.profile = clone(EMPTY_PROFILE);
      this.error = '';
      this.genError = '';
      this.screening = null;
      this.aiMessages = [];
      document.title = '健康档案理解';
    },

    async generate() {
      if (!this.selectedId || this.generating) return;
      this.resetState();
      this.generating = true;
      this.aiOpen = true;
      this.stage = '正在读取健康档案…';
      try {
        const res = await fetch(`./api/v1/students/${this.selectedId}`);
        if (!res.ok) throw new Error(`没有找到学号为 ${this.selectedId} 的档案`);
        const record = await res.json();
        this.record = record;
        await this.streamGenerate(record);
      } catch (err) {
        this.genError = `生成失败：${err}`;
        this.generating = false;
        this.stage = '';
      }
    },

    /* 把一份完整档案送入画像生成流程（SSE） */
    async streamGenerate(record) {
      this.generating = true;
      this.aiOpen = true;
      this.stage = '正在生成体质画像…';
      this.abortCtrl = new AbortController();
      try {
        await streamSSE('./api/v1/profile:analyze:stream', { record }, {
          signal: this.abortCtrl.signal,
          onEvent: (event, payload) => this.handleFrame(event, payload),
        });
      } catch (err) {
        if (err && err.name === 'AbortError') {
          this.pushAiNote('已手动停止生成。');
        } else {
          this.genError = `生成失败：${err}`;
        }
      } finally {
        this.generating = false;
        this.stage = '';
        this.abortCtrl = null;
      }
    },

    stopGenerate() {
      if (this.abortCtrl) this.abortCtrl.abort();
    },

    /* SSE 事件处理；未知事件静默忽略 */
    handleFrame(event, payload) {
      switch (event) {
        case 'status':
          this.stage = payload.message + '…';
          this.pushAiNote(payload.message + '…');
          break;
        case 'thinking':
          this.stage = '模型正在依据查表结果撰写画像…';
          this.appendThink(AI_TITLE, payload.text);
          break;
        case 'token':
          this.stage = '模型正在输出画像数据…';
          this.bumpProgress('画像', payload.text.length);
          break;
        case 'retry':
          this.stage = '输出未通过校验，正在重新生成…';
          this.pushAiNote('输出未通过校验，正在重新生成…');
          break;
        case 'result':
          this.applyProfile(payload);
          this.pushAiNote('体质画像生成完成。');
          break;
        case 'screening':
          this.screening = payload;
          this.pushAiNote(`健康筛查结论：${payload.conclusion}。不生成运动处方，档案理解报告照常生成。`);
          break;
        case 'error':
          this.genError = payload.message;
          this.pushAiNote('生成失败：' + payload.message);
          break;
      }
    },

    /* ---------- 渲染辅助 ---------- */

    /* 等级 → 徽标类名 + 进度条宽度。等级词来自国标：单项与综合是 优秀/良好/及格/不及格，
       体重指数是 正常/低体重/超重/肥胖；旧版留档里还有「较差」等说法 */
    levelMeta(level) {
      const s = level || '';
      if (s.includes('数据不足') || s.includes('不测')) return { cls: 'lv-na bar-na', width: '18%' };
      if (s.includes('优') || s === '正常') return { cls: 'lv-exc bar-exc', width: '95%' };
      if (s.includes('良')) return { cls: 'lv-good bar-good', width: '78%' };
      if (s.includes('不及格') || s.includes('差') || s.includes('弱') || s === '肥胖') return { cls: 'lv-fail bar-fail', width: '35%' };
      if (s) return { cls: 'lv-pass bar-pass', width: '60%' };
      return { cls: '', width: '0%' };
    },
    /* 维度进度条：有得分按得分画，旧版留档按等级估 */
    dimWidth(d) {
      if (d.score != null) return `${Math.max(4, Math.min(100, d.score))}%`;
      return this.levelMeta(d.level).width;
    },
    /* 维度徽标：一个项目时项目徽标已带得分，这里只写等级；多个项目加权平均时带上维度得分 */
    dimBadge(d) {
      if (!d.level) return '—';
      return d.score != null && (d.indicators || []).length > 1 ? `${d.level} · ${d.score} 分` : d.level;
    },
    /* 成绩原值：纯数字时带上单位 */
    rawText(i) {
      const raw = String(i.raw ?? '').trim();
      if (!raw) return '—';
      return i.unit && /^-?[\d.]+$/.test(raw) ? `${raw} ${i.unit}` : raw;
    },

    /* ---------- 依据卡片 ---------- */

    openRef(id) {
      if (id === 'TOTAL' ? this.overall.score_basis : this.factMap[id]) this.refPop = id;
    },
    closeRef() { this.refPop = null; },

    /* 导出 PDF：收起浮层后走浏览器打印，对话框里选「存储为 PDF」。
       打印前临时改页面标题，导出文件的默认文件名即带上学生姓名与日期 */
    exportPdf() {
      if (!this.hasData) return;
      this.refPop = null;
      this.aiOpen = false;
      const old = document.title;
      document.title = `健康档案理解_${this.profile.name || '学生'}_${this.dateOnly(this.profile.generated_at)}`;
      window.print();
      document.title = old;
    },

    parseDate(s) {
      if (!s) return null;
      const d = new Date(s);
      return isNaN(d.getTime()) ? null : d;
    },
    fmtDate(d) {
      const p = (n) => String(n).padStart(2, '0');
      return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
    },
    dateOnly(s) {
      const d = this.parseDate(s);
      return d ? this.fmtDate(d) : (s || '');
    },
  },
}).mount('#profile');
