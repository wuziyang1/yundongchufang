/* 录入表单的三个区块 mixin：运动前健康筛查、目标和已有运动、训练环境与时间。
   录入表单在处方报告页（从首页「录入档案」进入）；页面的表单默认值用 INTAKE_DEFAULTS 展开出这三块的字段 */

/* 预填值与 students.json 里孙浩然（BJ2025040243）的档案一致：筛查六项均为「没有」，直接提交能生成处方 */
window.INTAKE_DEFAULTS = {
  screening: {
    acute_warning: '没有',
    exercise_cardiac_symptoms: '没有',
    family_cardiac_history: '没有',
    medical_restrictions: '没有',
    injury_pain_concussion: '没有',
    current_illness: '没有',
  },
  goals: ['心肺耐力', '运动习惯'],
  pe_classes: '3',
  extracurricular: '暂无',
  strength_experience: '从未规律参加',
  likes: '游泳',
  scenes: ['家庭室内', '户外'],
  space: '中等',
  equipment: ['瑜伽垫'],
  supervision: '家长陪同',
  weeks: '8',
  available_time: '周二、周四、周六各30分钟',
};

window.IntakeFormMixin = {
  data() {
    return {
      intake: {
        questions: [
          { key: 'acute_warning', text: '现在是否有胸痛、晕厥、严重呼吸困难等紧急不适？' },
          { key: 'exercise_cardiac_symptoms', text: '过去运动时是否出现过胸痛、晕厥或异常心悸？' },
          { key: 'family_cardiac_history', text: '家族有年轻成员不明原因猝死或遗传性心脏病史吗？' },
          { key: 'medical_restrictions', text: '有医生运动限制或需要关注的疾病吗？' },
          { key: 'injury_pain_concussion', text: '近期有损伤、持续疼痛、脑震荡或手术吗？' },
          { key: 'current_illness', text: '现在是否发热、感染或明显身体不适？' },
        ],
        answers: ['没有', '有', '不清楚'],
        goals: ['上肢力量', '下肢爆发力', '协调能力', '心肺耐力', '柔韧', '运动习惯'],
        maxGoals: 2,
        peClasses: ['不清楚', '1', '2', '3', '4', '5'],
        strength: ['从未规律参加', '偶尔', '经常'],
        scenes: ['家庭室内', '学校', '户外', '专业场馆'],
        spaces: [
          { value: '较小', text: '较小，不方便跑动' },
          { value: '中等', text: '中等，可做基础运动' },
          { value: '较大', text: '较大，可开展短距离移动' },
        ],
        equipment: ['瑜伽垫', '篮球', '足球', '弹力带', '跳绳', '单杠', '标志线', '标志碟', '高度标志物'],
        supervision: ['家长陪同', '体育教师', '专业教练', '无人'],
        weeks: ['4', '6', '8'],
      },
    };
  },

  computed: {
    goalsFull() {
      return this.form.goals.length >= this.intake.maxGoals;
    },
  },

  methods: {
    /* 三个区块 → 档案里的三组字段 */
    intakeBlocks() {
      const f = this.form;
      return {
        health_screening: { ...f.screening },
        goals_and_activity: {
          goals: [...f.goals],
          pe_classes_per_week: f.pe_classes,
          extracurricular: f.extracurricular,
          strength_experience: f.strength_experience,
          likes: f.likes,
        },
        training_environment: {
          scenes: [...f.scenes],
          space: f.space,
          equipment: [...f.equipment],
          supervision: f.supervision,
          weeks: f.weeks,
          available_time: f.available_time,
        },
      };
    },
  },
};
