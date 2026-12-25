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

/* 国标总分用面积图；身体素质用按权重分段的横条。
   段宽由权重决定，标注均为国标单项得分。 */
const ScoreAreaChart = {
  props: { items: { type: Array, required: true }, compact: Boolean },
  emits: ['select'],
  methods: {
    number(value) { return value == null ? '—' : Number(value.toFixed(2)); },
    shortName(name) {
      const names = {
        '体重指数（BMI）': 'BMI', '一分钟跳绳': '跳绳', '一分钟仰卧起坐': '仰卧起坐',
        '坐位体前屈': '体前屈', '50米×8往返跑': '50×8 往返跑',
      };
      return names[name] || name;
    },
    label(item) {
      const score = item.score == null ? '缺测' : item.score + ' 分';
      return `${item.name} · ${score} · 权重 ${this.number(item.weight)}%`;
    },
    fillSize(score) { return `${Math.max(0, Math.min(100, score ?? 0))}%`; },
  },
  template: `
    <figure class="weighted-area" :class="{ 'area-compact': compact }"
            :aria-label="compact ? '加权评分条：每段宽度为权重，填充长度为单项得分' : '国标得分构成：每段宽度为国标权重，高度为单项得分'">
      <template v-if="compact">
        <div class="dimension-meter" aria-hidden="true">
          <div v-for="item in items" :key="item.name" class="dimension-segment" :style="{ flexGrow: item.weight }">
            <i :style="{ width: fillSize(item.score) }"></i>
          </div>
        </div>
        <figcaption class="dimension-details">
          <div v-for="item in items" :key="item.name" class="dimension-entry">
            <span class="dimension-test">{{ item.name }}</span>
            <span class="dimension-weight" v-if="items.length > 1 || item.originalWeight < 100">{{ number(item.weight) }}%</span>
            <span class="dimension-raw">{{ item.raw || '—' }}<span v-if="!item.ref && item.score != null"> · {{ item.score }} 分</span></span>
            <button v-if="item.ref && item.score != null" type="button" class="dimension-ref" @click="$emit('select', item.ref)" :aria-label="item.name + ' ' + item.score + '分，查看查表依据'">{{ item.score }} 分</button>
            <span v-if="item.originalWeight != null && Math.abs(item.originalWeight - item.weight) > 0.01" class="dimension-original">原权重 {{ number(item.originalWeight) }}%</span>
          </div>
        </figcaption>
      </template>
      <div v-else class="area-scroll">
        <div class="area-graph" :class="{ 'area-many': items.length > 3 }">
          <div v-if="!compact" class="area-axis" aria-hidden="true"><span>100</span><span>80</span><span>60</span><span>0</span></div>
          <div class="area-series">
            <div class="area-item" v-for="item in items" :key="item.name" :style="{ flexGrow: item.weight }" :title="label(item)">
              <div class="area-plot" :class="{ 'area-unmeasured': item.score == null }">
                <div v-if="item.score != null" class="area-fill" :style="compact ? { width: fillSize(item.score) } : { height: fillSize(item.score) }" aria-hidden="true"></div>
                <div class="area-score-label">
                  <button v-if="item.ref && item.score != null" type="button" class="area-score-button" @click="$emit('select', item.ref)" :aria-label="item.name + ' ' + item.score + '分，查看查表依据'">{{ item.score }}<small>分</small></button>
                  <span v-else-if="item.score != null" class="area-score-number">{{ item.score }}<small>分</small></span>
                  <span v-else class="area-no-score">缺测</span>
                </div>
              </div>
              <div class="area-item-label">
                <strong>{{ shortName(item.name) }}</strong>
                <span class="area-weight">{{ number(item.weight) }}%</span>
                <span v-if="item.raw" class="area-raw">{{ item.raw }}</span>
                <span v-if="item.originalWeight != null && item.originalWeight !== item.weight" class="area-raw">原权重 {{ number(item.originalWeight) }}%</span>
              </div>
            </div>
          </div>
        </div>
      </div>
      <figcaption v-if="!compact" class="area-legend"><span><i class="area-key earned"></i>已得分</span><span><i class="area-key potential"></i>未获得分</span><span v-if="items.some(item => item.score == null)"><i class="area-key missing"></i>缺测</span></figcaption>
    </figure>`,
};

createApp({
  components: { ScoreAreaChart, QaPanel },
  mixins: [AiPanelMixin],

  data() {
    return {
      profile: clone(EMPTY_PROFILE),
      // 这份报告是谁的：学号由首页带在地址里（?id=），档案原文用来在工具条上显示是哪名学生
      selectedId: '',
      demoCase: '',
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
    observationRows() {
      const exam = (this.record && this.record.physical_exam) || {};
      return [
        ['左眼视力', 'left_vision', 'ZYSL'], ['右眼视力', 'right_vision', 'YYSL'],
        ['左眼近视力', 'left_near_vision', 'ZYJSL'], ['右眼近视力', 'right_near_vision', 'YYJSL'],
        ['脊柱', 'spine', 'JZ'],
      ].map(([label, key, raw]) => {
        const value = String(this.basic[key] ?? exam[raw] ?? '').trim();
        return { label, value: value || '未提供', ref: 'VISION_' + key, wide: key === 'spine',
          evaluation: key === 'spine' ? null : ProfileRules.vision(value, key.includes('near'), this.basic.age ?? exam.NL) };
      });
    },
    dims() { return this.profile.fitness_dimensions || []; },
    legacyDimensions() {
      return this.dims.length > 0 && !this.dims.some((d) => d.dimension === '身体机能');
    },
    dimGroups() {
      if (this.legacyDimensions) return [{ name: '', dimensions: this.dims }];
      const basicNames = ['身体形态', '身体机能'];
      return [
        { name: '身体形态', icon: 'M4 4h16v16H4z M8 10q4-4 8 0 M12 12l2-3', dimensions: this.dims.filter((d) => d.dimension === '身体形态') },
        { name: '身体机能', icon: 'M12 3v8m0-3-4 5m4-5 4 5M9 6C5 7 2 15 3 19c1 2 6 0 7-2v-5m5-6c4 1 7 9 6 13-1 2-6 0-7-2v-5', dimensions: this.dims.filter((d) => d.dimension === '身体机能') },
        { name: '身体素质', icon: 'M2 12h5l3-8 4 16 3-8h5', dimensions: this.dims.filter((d) => !basicNames.includes(d.dimension)) },
      ].filter((group) => group.dimensions.length);
    },
    regenerateHref() { return `./profile?id=${encodeURIComponent(this.selectedId)}&run=1`; },
    overall() { return this.profile.overall || { strengths: [], weaknesses: [] }; },
    focus() { return this.profile.health_focus || []; },
    showBeijingExam() {
      const record = this.record || {};
      const grade = this.basic.grade || (record.physical_exam || {}).SCHOOL_GRADE || (record.fitness_test || {}).NJ;
      return ['primary', 'junior'].includes(ProfileRules.schoolStage(grade));
    },
    beijingScore() {
      return ProfileRules.estimate(this.overall.score);
    },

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
      if (id.startsWith('VISION_')) {
        const row = this.observationRows.find(row => row.ref === id);
        if (!row || !row.evaluation) return null;
        return {
          id: '视力',
          title: row.label + ' · ' + row.value,
          sub: [row.evaluation.scale, row.evaluation.label].filter(Boolean).join(' · '),
          text: row.evaluation.basis,
          sources: row.evaluation.sources,
        };
      }
      if (id === 'TOTAL') {
        const o = this.overall;
        return {
          id: '总分',
          title: '国标体质综合计分',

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
    const demo = params.get('demo');
    if (demo === 'complete' || demo === 'missing') {
      this.demoCase = demo;
      this.loadDemo();
      return;
    }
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
    /* 演示数据独立于正式档案与留档接口，复用同一套报告组件。 */
    async loadDemo() {
      this.loading = true;
      try {
        const res = await fetch('./static/examples/profile-' + this.demoCase + '.json');
        if (!res.ok) throw new Error('演示数据载入失败');
        const data = await res.json();
        this.record = data.record;
        this.applyProfile(data.profile);
      } catch (err) {
        this.error = String(err);
      } finally {
        this.loading = false;
      }
    },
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
    dimensionLabel(d) {
      return { '身体形态': '体重指数', '身体机能': '肺活量' }[d.dimension] || d.dimension;
    },
    /* 展示有效项目的归一化权重，旧报告缺少权重时均分显示。 */
    dimensionChartItems(d) {
      const items = d.indicators || [];
      const totalWeight = items.reduce((sum, item) => sum + (item.weight ?? 1), 0);
      return items.map((item) => ({
        name: item.name, score: item.score, ref: item.ref, raw: this.rawText(item),
        weight: totalWeight > 0 ? (item.weight ?? 1) * 100 / totalWeight : 100 / items.length,
        originalWeight: item.weight,
      }));
    },
    formatNumber(value) { return value == null ? '—' : Number(value.toFixed(2)); },
    qaScore(item, showName = true) {
      return [showName ? item.name : '', this.rawText(item), item.score == null ? '' : item.score + ' 分']
        .filter(Boolean).join(' ');
    },
    /* 成绩原值：纯数字时带上单位 */
    rawText(i) {
      const raw = String(i.raw ?? '').trim();
      if (!raw) return '—';
      return i.unit && /^-?[\d.]+$/.test(raw) ? `${raw} ${i.unit}` : raw;
    },

    /* ---------- 依据卡片 ---------- */

    openRef(id) {
      const vision = id.startsWith('VISION_') && this.observationRows.some(row => row.ref === id && row.evaluation);
      if (vision || (id === 'TOTAL' ? this.overall.score_basis : this.factMap[id])) this.refPop = id;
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
