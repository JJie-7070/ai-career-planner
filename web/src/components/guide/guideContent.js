// 全局机器人助手页面提示配置：只放面向学生的操作指引，不放免责声明与内部术语。
export const GUIDE_CONTENT = {
  workbench: {
    title: '工作台',
    autoExpand: true,
    tips: [
      '直接说出目标，比如“帮我匹配 Java 岗”',
      '需要生成内容或改动记录时，会先问你同不同意',
      '点右上角“学生速览”看最近匹配和报告；点击方向推荐可直接发起匹配',
    ],
  },
  student: {
    title: '我的画像',
    autoExpand: true,
    tips: [
      '上传简历或手动填写，都能生成你的能力画像',
      '简历支持 docx / pdf、10MB 内，约十几秒；手动填写至少填一项，技能按「技能名：掌握程度」填写',
      '在“我的画像档案”里切换、更新或删除；生成后可直接去人岗匹配',
    ],
  },
  explore: {
    title: '探方向',
    autoExpand: true,
    tips: [
      '方向推荐只覆盖部分常见方向，其他岗位可搜索后单独匹配',
      '点“去匹配”查看四个方面的得分和依据',
      '点“加入计划”把还缺的技能加到成长计划',
      '职业图谱里点击节点可查看岗位画像，深色是人工核对过的方向',
    ],
  },
  match: {
    title: '人岗匹配',
    autoExpand: true,
    tips: [
      '最多选 5 个岗位，一起对比',
      '在“高级设置”里调整四个方面的看重程度',
      '点开每个方面，能看到得分的具体依据',
    ],
  },
  reports: {
    title: '生涯报告',
    autoExpand: true,
    tips: [
      '生成一份报告大约需要 1–2 分钟',
      '报告可以自己改、让 AI 润色，也能对比旧版本',
      '可以导出 Word，也能直接去做简历优化或模拟面试',
    ],
  },
  prep: {
    title: '求职准备',
    autoExpand: true,
    tips: [
      '先上传原始简历，再选目标岗位和模板开始优化',
      '能看到每处怎么改的、哪些没采用，以及待你确认的建议',
      '模拟面试可以语音通话，也可以打字回答；浏览器不支持录音时直接打字即可',
    ],
  },
  interview: {
    title: '模拟面试',
    autoExpand: false,
    tips: [
      '先选好目标岗位、面试类型、深度和方式',
      '遇到不会的题可以跳过，评估时会如实说明',
      '面试结束后会从四个方面打分，还能加入成长计划',
    ],
  },
  plan: {
    title: '成长计划',
    autoExpand: true,
    tips: [
      '填好每周能投入多少时间，就能生成学习计划',
      '勾选完成任务后，可以把学到的技能更新到画像里',
      '再去人岗匹配测一次，看看同一岗位分数有没有提高',
    ],
  },
  'not-found': {
    title: '页面未找到',
    autoExpand: true,
    tips: ['当前页面不存在或已移动，可以返回工作台继续使用'],
  },
}

export const getGuideContent = (routeName) =>
  GUIDE_CONTENT[routeName] || GUIDE_CONTENT['not-found']
