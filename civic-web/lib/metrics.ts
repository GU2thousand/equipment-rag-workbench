export function passRate(passed: number, total: number) {
  return total ? (Math.round(passed * 1000 / total) / 10).toFixed(1) + '%' : '未测'
}
