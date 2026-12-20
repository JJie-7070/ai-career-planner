import { beforeEach, describe, expect, it, vi } from 'vitest'

describe('useStudent 当前学生全局状态', () => {
  beforeEach(() => {
    localStorage.clear()
    vi.resetModules()
  })

  it('setCurrentStudent 写入合法 ID 并持久化', async () => {
    const { currentStudentId, setCurrentStudent } = await import('../useStudent.js')
    setCurrentStudent('6')
    expect(currentStudentId.value).toBe(6)
    expect(localStorage.getItem('current_student_id')).toBe('6')
  })

  it('非法 ID 归空并清除持久化，避免下游沿用脏状态', async () => {
    localStorage.setItem('current_student_id', '5')
    const { currentStudentId, setCurrentStudent } = await import('../useStudent.js')
    setCurrentStudent(0)
    expect(currentStudentId.value).toBeNull()
    expect(localStorage.getItem('current_student_id')).toBeNull()
  })

  it('模块初始化从 localStorage 恢复当前学生', async () => {
    localStorage.setItem('current_student_id', '5')
    const { currentStudentId } = await import('../useStudent.js')
    expect(currentStudentId.value).toBe(5)
  })

  it('reconcileStudentList 保留有效当前学生', async () => {
    localStorage.setItem('current_student_id', '3')
    const { currentStudentId, reconcileStudentList } = await import('../useStudent.js')
    reconcileStudentList([{ student_id: 1 }, { student_id: 3 }])
    expect(currentStudentId.value).toBe(3)
    expect(localStorage.getItem('current_student_id')).toBe('3')
  })

  it('reconcileStudentList 失效 ID 回退首个有效学生并持久化', async () => {
    localStorage.setItem('current_student_id', '75')
    const { currentStudentId, reconcileStudentList } = await import('../useStudent.js')
    reconcileStudentList([{ student_id: 4 }, { student_id: 5 }])
    expect(currentStudentId.value).toBe(4)
    expect(localStorage.getItem('current_student_id')).toBe('4')
  })

  it('reconcileStudentList 无学生时清空失效 ID', async () => {
    localStorage.setItem('current_student_id', '75')
    const { currentStudentId, reconcileStudentList } = await import('../useStudent.js')
    reconcileStudentList([])
    expect(currentStudentId.value).toBeNull()
    expect(localStorage.getItem('current_student_id')).toBeNull()
  })
})
