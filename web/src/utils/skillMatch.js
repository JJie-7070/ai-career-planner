// 技能掌握判断：ASCII 技能名按词边界匹配，避免 Java 误命中 JavaScript；中文技能按包含匹配。
const ASCII_SKILL_RE = /^[a-z0-9+#.]+$/i
const SKILL_ALIASES = {
  sql: ['mysql', 'postgresql', 'postgres', 'oracle', 'sql server'],
}

const escapeRe = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')

export const buildSkillMatcher = (profile = {}) => {
  const skills = Array.isArray(profile?.专业技能) ? profile.专业技能 : []
  const names = skills
    .map((s) => String(s).split(/[：:]/)[0].trim().toLowerCase())
    .filter(Boolean)
  const text = [
    ...skills,
    ...(profile?.项目经历 || []),
    ...(profile?.实习经历 || []),
    ...(profile?.证书清单 || []),
  ].join(' ').toLowerCase()

  const hasAscii = (s) => {
    // 仅按字母做边界：Java 不命中 JavaScript，但 Vue 可以命中 Vue3、HTML 可以命中 HTML5
    const re = new RegExp(`(?<![a-z])${escapeRe(s)}(?![a-z])`, 'i')
    return re.test(text)
  }

  return (skill) => {
    const s = String(skill || '').trim().toLowerCase()
    if (!s) return false
    if (names.includes(s)) return true
    if (ASCII_SKILL_RE.test(s)) {
      if (hasAscii(s)) return true
      return (SKILL_ALIASES[s] || []).some(hasAscii)
    }
    return text.includes(s)
  }
}
