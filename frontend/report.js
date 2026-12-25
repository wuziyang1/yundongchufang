const { createApp } = Vue;

/* 处方生成流水线的五步，key 与后端 agent 事件里的 key 对应 */
const AGENT_STEPS = [
  { key: 'planner', name: '方案规划' },
  { key: 'designer', name: '课次设计' },
  { key: 'reviewer', name: '安全审核' },
  { key: 'progression', name: '周进阶' },
  { key: 'summary', name: '处方总述' },
];
const freshSteps = () => AGENT_STEPS.map((s) => ({ ...s, state: 'wait', note: '', seconds: 0, runs: 0 }));

/* 锻炼重点候选项：模型 goals 命中则勾选，未命中的 goals 作为「其他目标」展示 */
const GOAL_OPTIONS = [
  { text: '提高心肺耐力', kw: ['心肺', '耐力', '有氧'] },
  { text: '增加肌肉力量', kw: ['肌肉', '力量', '抗阻'] },
  { text: '提高柔韧性', kw: ['柔韧', '拉伸', '体前屈'] },
  { text: '减少脂肪', kw: ['减脂', '脂肪', '体重', '减重', 'BMI', '肥胖'] },
  { text: '改善平衡与协调', kw: ['平衡', '协调', '稳定'] },
  { text: '提升速度灵敏', kw: ['速度', '灵敏', '敏捷'] },
  { text: '改善体态姿势', kw: ['体态', '姿势', '脊柱', '含胸'] },
  { text: '养成运动习惯', kw: ['习惯', '依从', '坚持', '兴趣'] },
];

/* 体质测试项目：key 对应档案 fitness_test 字段 */
const FITNESS_ITEMS = [
  { key: 'FHLCJ', label: '肺活量', unit: 'ml' },
  { key: 'WSMCJ', label: '50米跑', unit: '秒' },
  { key: 'LDTYCJ', label: '立定跳远', unit: 'cm' },
  { key: 'ZWTQQCJ', label: '坐位体前屈', unit: 'cm' },
  { key: 'WSMWFPCJ', label: '50米×8往返跑', unit: '秒' },
  { key: 'YFZTSCJ', label: '一分钟跳绳', unit: '个' },
  { key: 'BBMCJ', label: '800米跑', unit: '' },
  { key: 'YQMCJ', label: '1000米跑', unit: '' },
  { key: 'YWQZCJ', label: '一分钟仰卧起坐', unit: '个' },
  { key: 'YTXSCJ', label: '引体向上', unit: '个' },
];

const GENERAL_TIPS = [
  '运动前充分热身，运动后做好拉伸。',
  '抗阻训练时避免憋气，保持均匀呼吸。',
  '出现不适立即停止运动并告知家长或教师。',
];

/* 展示文字清洗：旧留档会把「知识库暂无针对性资料，建议专业人员复核」这类
   面向内部审计的话写进条目文本，按分句整句剔除，页面不再出现这类字样 */
const META_CLAUSE = /知识库|检索|摘录|针对性资料|资料依据|专业人员复核|未经查表/;

function stripMetaClauses(text) {
  return String(text)
    .split(/(，|。|；|、|：|！|？|,|;|:)/)
    .filter((part, i) => i % 2 === 1 || !META_CLAUSE.test(part))
    .join('')
    .replace(/^[，。；、：！？,;:\s]+/, '')
    .replace(/[，。；、：！？,;:\s]+$/, '');
}

function sanitizePrescription(value) {
  if (typeof value === 'string') return stripMetaClauses(value);
  if (Array.isArray(value)) return value.map(sanitizePrescription);
  if (value && typeof value === 'object') {
    return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, sanitizePrescription(v)]));
  }
  return value;
}

/* 旧版留档（动作来自早期的 JSON 动作库）按编号前缀归类；新处方的动作类别由后端从知识库带出 */
const PREFIX_CATEGORY = {
  WUP: '热身', AER: '有氧', RES: '抗阻', COR: '核心',
  FLX: '柔韧', SPD: '速度灵敏', CLD: '放松',
};

/* 课表标签配色：素质类别 → 色组（图例按同一分组合并展示）。
   前半是知识库训练手册的素质分类，后半是旧版留档的分类 */
const CATEGORY_STYLE = {
  心肺耐力: 'aer', 肌肉耐力: 'str', 力量: 'str', 速度: 'spd', 灵敏: 'spd', 协调: 'spd',
  平衡: 'bal', 柔韧: 'cool', 综合: 'other', 常规活动: 'warm',
  热身: 'warm', 有氧: 'aer', 抗阻: 'str', 核心: 'str', 速度灵敏: 'spd', 放松: 'cool',
};
/* 旧版留档（知识库接入前生成）的图例 */
const LEGACY_LEGEND_LABELS = [
  { cls: 'warm', label: '热身' },
  { cls: 'aer', label: '有氧' },
  { cls: 'str', label: '力量 / 核心' },
  { cls: 'spd', label: '速度灵敏' },
  { cls: 'cool', label: '拉伸 / 放松' },
];
const LEGEND_LABELS = [
  { cls: 'aer', label: '心肺耐力' },
  { cls: 'str', label: '力量 / 肌肉耐力' },
  { cls: 'spd', label: '速度 / 灵敏 / 协调' },
  { cls: 'bal', label: '平衡' },
  { cls: 'cool', label: '柔韧拉伸' },
  { cls: 'warm', label: '常规活动' },
];

/* 每周强度档位的徽标配色：由低到高 */
const INTENSITY_STYLE = { 低强度: 'lv-low', 中低强度: 'lv-mid', 中等强度: 'lv-high' };

/* 周次的叫法：第一周、第二周… */
const WEEK_NUMERALS = ['一', '二', '三', '四', '五', '六', '七', '八'];
const weekTitle = (week) => `第${WEEK_NUMERALS[week - 1] || week}周`;

/* 动作详情弹层的分段：知识库动作条目按原书小标题拆出的各段 */
const DETAIL_SECTIONS = [
  { key: 'focus', label: '专项方向' },
  { key: 'requirements', label: '练习条件' },
  { key: 'purpose', label: '练习功能' },
  { key: 'start', label: '起始姿势' },
  { key: 'steps', label: '练习步骤' },
  { key: 'tips', label: '指导提示' },
  { key: 'safety', label: '安全事项' },
];

/* 空骨架：没有数据时报告版式照常渲染，字段留白而非整页隐藏 */
const EMPTY_FITT_ITEM = { value: '', detail: '' };
const EMPTY_RX = {
  student_id: '',
  name: '',
  generated_at: '',
  versions: {},
  goals: [],
  fitt_vp: {
    frequency: { ...EMPTY_FITT_ITEM }, intensity: { ...EMPTY_FITT_ITEM },
    time: { ...EMPTY_FITT_ITEM }, type: { ...EMPTY_FITT_ITEM },
    volume: { ...EMPTY_FITT_ITEM }, progression: { ...EMPTY_FITT_ITEM },
  },
  weekly_plan: [],
  exercise_details: [],
  intensity_control: {
    target_hr_zone: { lower: null, upper: null, formula_note: '' },
    rpe_range: '', rpe_scale: '', talk_test: '', stop_signals: [], evidence_ids: [],
  },
  forbidden_or_limited: [],
  check_notice: '',
  // 依据链路：国标评分（S 条目）、知识库摘录（E 条目）、生成时的知识库状态
  assessment: [],
  evidence: [],
  knowledge_base: { available: false, fingerprint: '', retrieval_mode: '', stage: '', documents: [], topics: [] },
  disclaimer: '',
};
const clone = (o) => JSON.parse(JSON.stringify(o));

/* 自行录入表单的默认值：预填孙浩然（BJ2025040243）的完整档案，健康筛查六项均为「没有」，
   不改任何字段直接提交也能走通保存与生成流程 */
const DEFAULT_FORM = {
  name: '孙浩然', gender: '男', age: '13', grade: '初一',
  height: '160.0', weight: '68.5', fhl: '2350',
  left_vision: '', right_vision: '', left_near_vision: '', right_near_vision: '', spine: '',
  wsm: '9.4', ldty: '172', zwtqq: '3.5', yfzts: '', wsmwfp: '',
  yqm: '5分05秒', bbm: '', ytxs: '1', ywqz: '',
  ...INTAKE_DEFAULTS,
};

createApp({
  mixins: [AiPanelMixin, IntakeFormMixin],
  components: { QaPanel },

  data() {
    return {
      rx: clone(EMPTY_RX),
      record: null,
      hasData: false,
      // 这份报告是谁的：学号由首页带在地址里（?id=），录入新档案保存后换成新学号
      selectedId: '',
      generating: false,
      stage: '',
      genError: '',
      // 生成流水线五步的进度：wait 等待 / run 进行中 / retry 修改中 / done 完成 / failed 未完成
      agentSteps: freshSteps(),
      // 健康筛查不通过时的结论；有值即表示该学生不生成处方
      screening: null,
      exerciseMap: {},
      // 右上角选中的周次（1–4），默认第一周
      weekFilter: 1,
      pop: { show: false, pinned: false, up: false, x: 0, y: 0, pill: null },
      refPop: null,
      showForm: false,
      form: clone(DEFAULT_FORM),
      formSaving: false,
      formError: '',
      generalTips: GENERAL_TIPS,
    };
  },

  computed: {
    /* ---------- 工具条 ---------- */

    /* 回首页时带上当前学生，首页据此选中同一份档案 */
    homeHref() {
      return this.selectedId ? './?id=' + encodeURIComponent(this.selectedId) : './';
    },
    /* 工具条上的标题：录入档案时是表单名，其余时候是这份报告的学生 */
    toolbarTitle() {
      if (this.showForm) return '录入档案';
      if (!this.record) return '';
      const b = this.basic;
      const who = [`${b.grade || ''}${b.gender || ''}`, b.age ? `${b.age}岁` : ''].filter(Boolean);
      return [this.record.name, ...who].filter(Boolean).join(' · ');
    },

    /* ---------- 1 基本信息：原始档案（体检 / 体测） ---------- */

    /* 基本信息直接取原始档案的体检字段 */
    basic() {
      const e = this.rawExam;
      return { gender: e.XB, age: e.NL, grade: e.SCHOOL_GRADE, height: e.SG, weight: e.TZ };
    },
    /* BMI 由档案身高体重现算，保留 1 位小数 */
    bmi() {
      const h = Number(this.rawExam.SG);
      const w = Number(this.rawExam.TZ);
      if (!h || !w) return '';
      return (w / ((h / 100) ** 2)).toFixed(1);
    },

    rawExam() {
      return (this.record && this.record.physical_exam) || {};
    },
    rawFitness() {
      return (this.record && this.record.fitness_test) || {};
    },

    /* 体检数据：肺活量、视力、脊柱筛查 */
    examRows() {
      const e = this.rawExam;
      const jz = (e.JZ || '').trim();
      return [
        { label: '肺活量', value: e.FHL, unit: 'ml' },
        { label: '左眼视力', value: e.ZYSL },
        { label: '右眼视力', value: e.YYSL },
        { label: '左眼近视力', value: e.ZYJSL },
        { label: '右眼近视力', value: e.YYJSL },
        { label: '视力评价', value: e.JSLPJ },
        { label: '脊柱筛查', value: jz, wide: true, warn: !!jz && !['正常', '未见异常', '未发现异常', '无异常'].includes(jz) },
      ];
    },

    /* 国标评分（S 条目）按档案字段名索引：后端按知识库里的评分表查表得到 */
    scoreByKey() {
      const map = {};
      (this.rx.assessment || []).forEach((a) => { map[a.key] = a; });
      return map;
    },
    bmiScore() {
      return this.scoreByKey.BMI || null;
    },

    /* 体测成绩：成绩取自档案 fitness_test；得分与等级取自国标评分（没有评分时只显示成绩） */
    fitnessRows() {
      const ft = this.rawFitness;
      const rows = [];
      FITNESS_ITEMS.forEach((it) => {
        const raw = String(ft[it.key] ?? '').trim();
        if (!raw) return;
        rows.push({
          name: it.label,
          value: it.unit && /^[\d.]+$/.test(raw) ? `${raw} ${it.unit}` : raw,
          score: this.scoreByKey[it.key] || null,
        });
      });
      return rows;
    },

    /* 1.3 训练信息：学生与家长填写的内容，随档案交给模型，每周练几天、每次多长、选什么动作都受它影响。
       档案里的「计划训练周期」不在此列：处方固定 4 周，它目前不生效 */
    trainingRows() {
      const g = (this.record && this.record.goals_and_activity) || {};
      const e = (this.record && this.record.training_environment) || {};
      const list = (v) => (Array.isArray(v) ? v.filter(Boolean).join('、') : (v || ''));
      const pe = String(g.pe_classes_per_week || '').trim();
      return [
        { label: '可训练时间', value: e.available_time, wide: true },
        { label: '每周体育课', value: /^\d+$/.test(pe) ? `${pe} 节` : pe },
        { label: '课外运动', value: g.extracurricular },
        { label: '力量训练经历', value: g.strength_experience },
        { label: '喜欢的运动', value: g.likes },
        { label: '希望改善', value: list(g.goals), wide: true },
        { label: '锻炼场景', value: list(e.scenes), wide: true },
        { label: '活动空间', value: e.space },
        { label: '陪同人', value: e.supervision },
        { label: '可用器材', value: list(e.equipment), wide: true },
      ];
    },

    goalOptions() {
      const goals = this.rx.goals || [];
      return GOAL_OPTIONS.map((o) => ({
        text: o.text,
        on: goals.some((g) => o.kw.some((k) => g.includes(k))),
      }));
    },
    extraGoals() {
      const goals = this.rx.goals || [];
      return goals.filter((g) => !GOAL_OPTIONS.some((o) => o.kw.some((k) => g.includes(k))));
    },

    hrText() {
      const z = this.rx.intensity_control.target_hr_zone || {};
      if (z.lower && z.upper) return `${z.lower}–${z.upper} 次/分`;
      return this.rx.fitt_vp.intensity.value || '—';
    },
    stopSignals() {
      const s = this.rx.intensity_control.stop_signals || [];
      return s.length ? s.join('、') : '胸闷、胸痛、头晕、呼吸困难、关节锐痛';
    },

    /* 3 运动方案一览表 */
    planRows() {
      const f = this.rx.fitt_vp;
      const ic = this.rx.intensity_control;
      const z = ic.target_hr_zone || {};
      const rpe = `RPE ${ic.rpe_range || '—'}${ic.rpe_scale ? `（${ic.rpe_scale}）` : ''}`;
      const hrLine = z.lower && z.upper ? `靶心率 ${z.lower}–${z.upper} 次/分　${rpe}` : rpe;
      const row = (label, k, cls, item, detail) => ({
        label, k, cls, value: item.value, detail: detail ?? item.detail, refs: item.evidence_ids || [],
      });
      return [
        row('(Type) 运动类型', 'T', 't2', f.type),
        row('(Intensity) 运动强度', 'I', 'i', f.intensity, `${hrLine}　${f.intensity.detail || ''}`.trim()),
        row('(Time) 运动时间', 'T', 't', f.time),
        row('(Frequency) 运动频率', 'F', 'f', f.frequency),
        row('(Volume) 周运动总量', 'V', 'v', f.volume),
        row('(Progression) 运动进阶', 'P', 'p', f.progression, f.progression.detail || ''),
      ];
    },

    /* ---------- 4 四周训练计划 ---------- */

    /* 4 周计划 → 每周一块：本周概况 + 周一到周日的课表行。
       课表每天一行，动作按 热身→主体→放松 的块顺序平铺成标签 */
    schedule() {
      return (this.rx.weekly_plan || []).filter((w) => w.week && Array.isArray(w.days)).map((w) => {
        const days = w.days.map((d) => {
          const pills = [];
          (d.blocks || []).forEach((b, bi) => {
            (b.items || []).forEach((it, ii) => {
              const category = this.categoryOf(it);
              pills.push({
                week: w.week, day: d.day,
                key: `${w.week}-${d.day}-${bi}-${ii}`,
                id: it.exercise_id,
                name: it.name,
                dosage: it.dosage || '',
                notes: it.notes || '',
                phase: b.phase || '',
                category,
                cls: CATEGORY_STYLE[category] || 'other',
                refs: it.evidence_ids || [],
                // 常规活动的名称没有在知识库摘录里找到：后端标记为待核实
                unverified: it.verified === false,
                // 这名学生做这个动作的风险提示；没有风险的动作没有这一项
                risk: it.risk || null,
              });
            });
          });
          return {
            key: `${w.week}-${d.day}`,
            day: d.day,
            theme: d.theme || (d.is_training_day ? '训练日' : '休息'),
            rest: !d.is_training_day,
            pills,
            minutes: d.is_training_day && d.total_minutes ? `约 ${d.total_minutes} 分钟` : '—',
          };
        });
        return {
          week: w.week,
          title: weekTitle(w.week),
          phase: w.phase || '',
          focus: w.focus || '',
          change: w.change || '',
          condition: w.condition || '',
          rationale: w.rationale || '',
          refs: w.evidence_ids || [],
          days,
          load: w.sessions_per_week ? `每周训练 ${w.sessions_per_week} 天` : '',
          level: w.intensity_level || '',
          levelCls: INTENSITY_STYLE[w.intensity_level] || '',
          levelNote: w.intensity_note || '',
        };
      });
    },
    /* 当前显示的周次：默认第一周 */
    activeWeek() {
      const weeks = this.schedule.map((w) => w.week);
      return weeks.includes(this.weekFilter) ? this.weekFilter : (weeks[0] || 0);
    },
    /* 旧版留档（一周课表，或没有每日安排的 4 周计划）：不渲染，提示重新生成 */
    legacyPlan() {
      return (this.rx.weekly_plan || []).length > 0 && !this.schedule.length;
    },
    /* 图例只列出本处方实际用到的类别组 */
    legendCats() {
      const seen = new Set();
      this.schedule.forEach((w) => w.days.forEach((d) => d.pills.forEach((p) => seen.add(p.cls))));
      const labels = this.hasEvidenceChain ? LEGEND_LABELS : LEGACY_LEGEND_LABELS;
      return labels.filter((l) => seen.has(l.cls));
    },
    /* 概览条：类型 · 强度（靶心率）· 进阶，取自 FITT-VP */
    planBanner() {
      const f = this.rx.fitt_vp;
      const z = this.rx.intensity_control.target_hr_zone || {};
      const hr = z.lower && z.upper ? `靶心率 ${z.lower}–${z.upper} 次/分` : '';
      return [f.type.value, f.intensity.value, hr, f.progression.value]
        .filter(Boolean).join(' · ');
    },
    /* 弹层详情：知识库动作条目的各段文字与出处；旧版留档则是要点与常见错误 */
    popDetail() {
      const d = this.pop.pill ? this.detailOf(this.pop.pill.id) : {};
      return {
        sections: DETAIL_SECTIONS
          .map((sec) => ({ label: sec.label, text: d[sec.key] || '' }))
          .filter((sec) => sec.text),
        equipment: (d.equipment || []).filter((e) => e && e !== '无').join('、'),
        dosage_hint: d.dosage_hint || '',
        focus: d.focus || '',
        source: d.source || '',
        key_points: d.key_points || [],
        common_errors: d.common_errors || [],
      };
    },

    /* ---------- 依据引用与卡片 ---------- */

    evidenceMap() {
      const map = {};
      (this.rx.evidence || []).forEach((e) => { map[e.id] = e; });
      (this.rx.assessment || []).forEach((a) => { map[a.id] = a; });
      return map;
    },
    /* 这份处方有没有依据链路：知识库改造之前生成的留档没有 */
    hasEvidenceChain() {
      return !!(this.rx.knowledge_base && this.rx.knowledge_base.available);
    },
    /* 依据卡片内容：把当前弹出的条目归一成卡片字段（S = 国标评分，E = 知识库摘录） */
    refCard() {
      const e = this.refPop;
      if (!e) return null;
      if (String(e.id).startsWith('S')) {
        return {
          id: e.id,
          fact: true,
          title: `${e.name}：${e.raw}${e.unit ? ` ${e.unit}` : ''}`,
          sub: e.source || '',
          score: e.score,
          level: e.level,
          text: e.basis || '',
        };
      }
      return {
        id: e.id,
        fact: false,
        title: e.doc_title || e.source || '',
        sub: [e.section, e.pages && `第 ${e.pages} 页`].filter(Boolean).join(' · ') || e.source || '',
        kind: e.doc_kind || '',
        topics: e.topics || [],
        citedBy: e.cited_by || [],
        text: e.content || '',
      };
    },

  },

  watch: {
    /* 切换周次时收起已钉住的动作详情弹层：它指向的那一周已经不显示了 */
    weekFilter() {
      this.closePop();
    },
  },

  mounted() {
    // 动作详情弹层：点击标签与弹层以外的区域关闭；滚动后 fixed 定位失效，直接收起。
    // 依据卡片（.ev-pop）打开期间的点击与滚动不收起底下的动作弹层，关掉卡片后还能接着看
    document.addEventListener('click', (e) => {
      if (!this.pop.show || !this.pop.pinned) return;
      if (e.target.closest('.move-pop, .ev-pop') || e.target.closest('.sd-items .pill')) return;
      this.closePop();
    });
    // 点击动作前浏览器可能刚把课表滚进视口，延迟到达的滚动事件不应关闭新弹层。
    window.addEventListener('scroll', (e) => {
      if (!this.pop.show) return;
      if (e.target instanceof Element && e.target.closest('.move-pop')) return;
      if (this.refPop) return;
      if (e.target === document && window.scrollY === this.pop.scrollY) return;
      this.closePop();
    }, true);
    // Esc 关闭依据卡片
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && this.refPop) this.closeRef();
    });

    // 本页由首页带参数进入：?intake=1 录入档案，?id=学号 查看已有处方，再带 run=1 则立即生成
    const params = new URLSearchParams(location.search);
    const id = params.get('id') || '';
    if (params.has('intake')) {
      this.showForm = true;
    } else if (!id) {
      location.replace('./');
    } else {
      this.selectedId = id;
      if (params.has('run')) {
        // 地址里去掉 run：生成期间或之后刷新页面，载入的是留档结果，不会再生成一遍
        this.setAddress(id);
        this.generate();
      } else {
        this.loadSaved();
      }
    }
  },

  methods: {
    /* ---------- 载入已有结果 ---------- */

    setAddress(studentId) {
      history.replaceState(null, '', './report?id=' + encodeURIComponent(studentId));
    },

    /* 载入这名学生已有的处方，没有留档就留着空白版面并提示回首页生成。
       健康筛查不通过的学生不会有处方，只显示筛查结论 */
    async loadSaved() {
      this.resetState();
      try {
        const res = await fetch(`./api/v1/pregenerated/${this.selectedId}`);
        if (res.status === 404) {
          this.fetchRecord(this.selectedId);
          this.genError = '这名学生还没有运动处方，请回到首页点「生成运动处方」。';
          return;
        }
        if (!res.ok) {
          this.genError = `载入失败：${(await res.json()).detail || res.status}`;
          return;
        }
        const data = await res.json();
        // 原始档案单独拉取：报告头部的基本信息 / 体检 / 体测直接展示档案原文
        this.fetchRecord(this.selectedId);

        if (data.screening) { this.screening = data.screening; }

        if (data.prescription) {
          this.applyResult(data.prescription);
        } else if (!data.screening) {
          this.genError = '这名学生的已有结果里没有运动处方，请回到首页点「生成运动处方」。';
        }
      } catch (err) {
        this.genError = `载入失败：${err}`;
      }
    },

    /* ---------- 实时生成 ---------- */

    fetchRecord(studentId) {
      if (!studentId) return;
      fetch(`./api/v1/students/${studentId}`)
        .then((r) => (r.ok ? r.json() : null))
        .then((rec) => { if (rec) this.record = rec; })
        .catch(() => {});
    },

    applyResult(rx) {
      // 展示前清洗：剔除「知识库暂无针对性资料」一类的内部字样
      rx = sanitizePrescription(rx);
      // 旧版留档没有依据链路字段：用空骨架补齐，模板不必逐处判空
      this.rx = { ...clone(EMPTY_RX), ...rx };
      // 动作详情只取这份处方自带的（后端从知识库动作条目回填），不再另拉动作库
      this.exerciseMap = {};
      (this.rx.exercise_details || []).forEach((e) => { this.exerciseMap[e.id] = e; });
      this.hasData = true;
      document.title = `${rx.name || ''}运动处方报告`;
    },

    resetState() {
      this.rx = clone(EMPTY_RX);
      this.record = null;
      this.hasData = false;
      this.genError = '';
      this.screening = null;
      this.aiMessages = [];
      this.agentSteps = freshSteps();
      this.weekFilter = 1;
      this.closePop();
      document.title = '运动处方报告';
    },

    async generate() {
      if (!this.selectedId || this.generating) return;
      this.resetState();
      this.generating = true;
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

    /* 把一份完整档案送入处方生成流程（SSE） */
    async streamGenerate(record) {
      this.generating = true;
      this.aiOpen = true;
      this.stage = '正在生成运动处方…';
      this.abortCtrl = new AbortController();
      try {
        await streamSSE('./api/v1/prescription:generate', { record }, {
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

    /* 导出 PDF：收起浮层后走浏览器打印，对话框里选「存储为 PDF」。四周的课表在打印样式里全部展开。
       打印前临时改页面标题，导出文件的默认文件名即带上学生姓名与日期 */
    exportPdf() {
      if (!this.hasData) return;
      this.closePop();
      this.refPop = null;
      this.aiOpen = false;
      const old = document.title;
      document.title = `运动处方_${this.rx.name || '学生'}_${this.dateOnly(this.rx.generated_at)}`;
      window.print();
      document.title = old;
    },

    /* ---------- 自行录入 ---------- */

    buildRecord() {
      const f = this.form;
      if (!f.name || !f.age || !f.height || !f.weight) {
        this.formError = '请至少填写姓名、年龄、身高、体重';
        return null;
      }
      this.formError = '';
      const today = new Date().toISOString().slice(0, 10);
      return {
        student_id: '',
        name: f.name,
        school: '',
        physical_exam: {
          XB: f.gender, NL: f.age, SG: f.height, TZ: f.weight,
          FHL: f.fhl, SCHOOL_GRADE: f.grade, UP_TIME: today,
          ZYSL: f.left_vision, YYSL: f.right_vision,
          ZYJSL: f.left_near_vision, YYJSL: f.right_near_vision, JZ: f.spine,
        },
        fitness_test: {
          NJ: f.grade, XB: f.gender, SGCJ: f.height, TZCJ: f.weight, FHLCJ: f.fhl,
          WSMCJ: f.wsm, LDTYCJ: f.ldty, ZWTQQCJ: f.zwtqq, YFZTSCJ: f.yfzts,
          WSMWFPCJ: f.wsmwfp,
          YQMCJ: f.yqm, BBMCJ: f.bbm, YTXSCJ: f.ytxs, YWQZCJ: f.ywqz,
        },
        ...this.intakeBlocks(),
      };
    },

    async submitCustom() {
      if (this.formSaving || this.generating) return;
      const record = this.buildRecord();
      if (!record) return;

      this.formSaving = true;
      let saved;
      try {
        const res = await fetch('./api/v1/students', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(record),
        });
        if (!res.ok) {
          let detail = `HTTP ${res.status}`;
          try { detail = (await res.json()).detail || detail; } catch (e) { /* 原样提示 */ }
          this.formError = `保存失败：${detail}`;
          return;
        }
        saved = await res.json();
      } catch (err) {
        this.formError = `保存失败：${err}`;
        return;
      } finally {
        this.formSaving = false;
      }

      // 新档案已落盘：地址换成它的学号（刷新页面时载入这份结果，而不是回到空表单），再直接走生成流程。
      // 报告版面挂在 v-if="!showForm" 下，先收起录入表单，结果才看得见
      this.selectedId = saved.student_id;
      this.setAddress(saved.student_id);
      this.showForm = false;
      this.resetState();
      this.record = saved;
      await this.streamGenerate(saved);
    },

    /* SSE 事件处理；未知事件（如旧后端的 profile）静默忽略 */
    handleFrame(event, payload) {
      switch (event) {
        case 'status':
          this.stage = payload.message + '…';
          this.pushAiNote(payload.message + '…');
          break;
        case 'agent':
          this.handleAgent(payload);
          break;
        case 'thinking':
          this.stage = `${payload.name}：模型正在思考…`;
          this.appendThink(`${payload.name} · 模型分析`, payload.text);
          break;
        case 'token':
          this.stage = `模型正在写入${payload.name}…`;
          this.bumpProgress(payload.name, payload.text.length);
          break;
        case 'result':
          this.applyResult(payload);
          this.pushAiNote('运动处方生成完成。');
          break;
        case 'screening':
          this.screening = payload;
          // 抽屉会盖住右侧的筛查结论，这次没有模型输出可看，直接收起
          this.aiOpen = false;
          this.pushAiNote(`健康筛查结论：${payload.conclusion}，不生成运动处方。`);
          break;
        case 'error':
          this.genError = payload.message;
          this.pushAiNote('生成失败：' + payload.message);
          break;
      }
    },

    /* 流水线里某一步的状态变化：更新五步进度，并在抽屉里记一行。
       同一步可能运行多次（课次设计被审核打回后修改、周进阶逐周运行），耗时累加 */
    handleAgent(payload) {
      const step = this.agentSteps.find((s) => s.key === payload.key);
      if (!step) return;
      const title = payload.label ? `${payload.name}（${payload.label}）` : payload.name;
      switch (payload.state) {
        case 'start':
          step.runs += 1;
          step.state = 'run';
          step.note = payload.label || '进行中';
          this.stage = `${title}…`;
          this.pushAiNote(`${title}：开始`);
          break;
        case 'retry': {
          const problems = payload.problems || [];
          const first = (problems[0] || '').slice(0, 70);
          const more = problems.length > 1 ? `（共 ${problems.length} 处）` : '';
          step.state = 'retry';
          step.note = `第 ${payload.attempt} 次`;
          this.stage = `${title}：输出未通过校验，正在修改…`;
          this.pushAiNote(`${title}：输出未通过校验，正在修改${first ? `——${first}${more}` : ''}`);
          break;
        }
        case 'done':
          step.seconds += payload.seconds || 0;
          step.state = 'done';
          step.note = `${Math.round(step.seconds)} 秒`;
          this.pushAiNote(`${title}：完成，用时 ${Math.round(payload.seconds || 0)} 秒`);
          break;
        case 'skip':
          // 这一步不需要调用模型（如某一周与上一周相同）
          if (step.state !== 'run' && step.state !== 'retry') {
            step.state = 'done';
            step.note = step.runs ? `${Math.round(step.seconds)} 秒` : '沿用';
          }
          this.pushAiNote(`${title}：${payload.message}`);
          break;
        case 'failed':
          step.state = 'failed';
          step.note = '未完成';
          this.pushAiNote(`${title}：未完成`);
          break;
      }
    },

    /* ---------- 渲染辅助 ---------- */

    detailOf(id) { return this.exerciseMap[id] || {}; },

    categoryOf(it) {
      const d = this.detailOf(it.exercise_id);
      if (d.category) return d.category;
      // 没有编号的是常规活动（步行、慢跑等，依据来自知识库摘录而不是动作条目）
      if (!it.exercise_id) return '常规活动';
      const prefix = (it.exercise_id || '').split('-')[0];
      return PREFIX_CATEGORY[prefix] || '';
    },

    /* ---------- 依据引用 ---------- */

    /* 引用角标的悬停提示：出处，或评分结论 */
    refTitle(id) {
      const e = this.evidenceMap[id];
      if (!e) return id;
      return e.source ? `${e.source}` : id;
    },
    /* 点击依据角标：就地弹出对应条目的卡片（S = 国标评分，E = 知识库摘录） */
    openRef(id) {
      const e = this.evidenceMap[id];
      if (e) this.refPop = e;
    },
    closeRef() { this.refPop = null; },
    levelCls(level) {
      return {
        优秀: 'lv-a', 良好: 'lv-b', 及格: 'lv-c', 不及格: 'lv-d',
        正常: 'lv-a', 超重: 'lv-c', 低体重: 'lv-c', 肥胖: 'lv-d',
      }[level] || 'lv-c';
    },

    /* ---------- 动作详情弹层 ---------- */

    /* fixed 定位：贴着标签下方弹出，靠近视口底部时翻到上方 */
    placePop(evt) {
      const r = evt.currentTarget.getBoundingClientRect();
      this.pop.scrollY = window.scrollY;
      const width = 340;
      this.pop.x = Math.max(8, Math.min(r.left, window.innerWidth - width - 12));
      this.pop.up = r.top > window.innerHeight - r.bottom;
      this.pop.maxHeight = Math.max(120, Math.min(380, (this.pop.up ? r.top : window.innerHeight - r.bottom) - 16));
      this.pop.y = this.pop.up ? r.top - 8 : r.bottom + 8;
    },
    /* 动作详情弹层只由点击触发（悬停不弹出） */
    pillClick(evt, pill) {
      if (this.pop.pinned && this.pop.pill && this.pop.pill.key === pill.key) {
        this.closePop();
        return;
      }
      this.pop.pill = pill;
      this.placePop(evt);
      this.pop.show = true;
      this.pop.pinned = true;
    },
    closePop() {
      this.pop.show = false;
      this.pop.pinned = false;
    },

    riskCls(level) { return { 高: 'high', 中: 'mid', 低: 'low' }[level] || 'mid'; },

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
}).mount('#report');
