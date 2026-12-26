/**
 * Where a number of the algorithm comparison comes from, in words (features 53 and 69).
 *
 * The platform says two things of every result, and the page shows both as the platform says them
 * rather than guessing. `provenance` says where an algorithm's implementation — or the data it read
 * — comes from: the reference implementation of a demonstration script, a curve archived earlier,
 * or a run the containerized engine made. And every metric and every curve says its own `origin`:
 * measured on this host, modelled by the algorithm's own model, or read from an archived curve.
 * A timing measured here and an estimate a script models are never shown as the same thing.
 */

import type { AlgorithmValueOrigin } from "../api/types"

/** An algorithm's implementation or its data, in a word. One the console has no word for is named as the platform wrote it. */
export function provenanceLabel(provenance: string): string {
  const labels: Readonly<Record<string, string>> = {
    demo_script_reference: "演示脚本参考实现",
    archive_curve: "归档曲线",
    ns3_5g_lena: "ns-3 + 5G-LENA",
  }
  return labels[provenance] ?? provenance
}

/** One sentence on what a result of a provenance holds for: its model's boundary. */
export function provenanceBoundary(provenance: string): string {
  const sentences: Readonly<Record<string, string>> = {
    demo_script_reference:
      "这是按演示脚本的逻辑作出的参考实现：是方法的可运行模型，不是训练好的模型，也不是课题本身的算法。",
    archive_curve: "结果与一条归档曲线对照过：报告的误差是模型输出与归档数据之间的差。",
    ns3_5g_lena: "信道取自一次由容器化 ns-3 + 5G-LENA 引擎作出的运行，不是 Python 引擎的估算。",
  }
  return sentences[provenance] ?? "结果由这个注册的算法插件给出。"
}

/** A metric's or a curve's origin, in a word. */
export function originLabel(origin: AlgorithmValueOrigin): string {
  const labels: Readonly<Record<AlgorithmValueOrigin, string>> = {
    measured: "本机实测",
    modelled: "脚本模型估算",
    archived: "归档曲线",
  }
  return labels[origin]
}
