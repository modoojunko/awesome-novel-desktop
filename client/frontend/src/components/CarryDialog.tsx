/**
 * 迁移告知卡（c-lossless-upgrade）：四步闭环——① 告知（作品＋模型配置两块平级
 * 清单）→ ② 用户点「立即迁移」（唯一操作）→ ③ 进度（**锁定**：
 * 无取消/无收起——引擎单事务长写锁，收起去写作会撞 database is locked；关窗＝
 * 中断，下次重来无半成品）→ ④ 完成点确认收尾（队列在这时才放行给能力包弹窗）。
 *
 * 数据面＝carryStore 单例（进度轮询/job 报告）；结构对齐原型
 * docs/design-c/prototypes/upgrade-carry.html（.mcard/两块 section 清单/警示块）。
 * 多候选口径：本卡只针对 recommended 那份；更早候选留一行提示，入口在
 * 「账户 › 本机旧版本数据」（LegacyMigrateModal 手动路径）。
 */

import { useEffect, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import Modal from '@/components/design/Modal';
import AssistantMigrationPanel from '@/components/AssistantMigrationPanel';
import { ASSISTANT_MIGRATION_BOUNDARY } from '@/lib/assistantMigration';
import { api } from '@/lib/api';
import { toast } from '@/lib/toast';
import { finishDialog } from '@/lib/dialogQueue';
import { queryKeys } from '@/lib/queryKeys';
import { ackCarryReceipt, attachCarryJob, resetCarryJob, useCarryStore, watchCarryJob, type CarryReport } from '@/lib/carryStore';
import type { LegacyCandidate } from '@/hooks/useLegacyDb';

type Step = 'card' | 'progress' | 'result';

/** 缺口清单（c-carry-degrade-remigrate /gaps）：旧版有、这一版没有的实名内容。 */
interface GapList {
  books: Array<{ name: string; words: number }>;
  books_total: number;
  configs: string[];
  configs_total: number;
  library_total?: number;
}

const fmtWords = (n: number): string => (n >= 10000 ? `${(n / 10000).toFixed(1)} 万` : `${n}`);

/**
 * 结果卡实名明细（c-carry-retry-complete）：把「不完整」落到具体缺了什么——
 * 整表跳过列名、缺几本书、哪些表缺几行；一样都对不上时才退回泛化文案。
 */
function carryGaps(report: CarryReport): string[] {
  const lines: string[] = [];
  const skipped = report.tables_skipped ?? [];
  if (skipped.length > 0) {
    lines.push(`这些数据段未能迁移：${skipped.map((s) => s.table).join('、')}`);
  }
  const src = report.book_count_source ?? null;
  const present = report.book_count_present ?? report.book_count_migrated ?? null;
  if (src != null && present != null && present < src) {
    lines.push(`有 ${src - present} 本书未能迁移`);
  }
  const missing = (report.tables ?? []).filter((t) => (t.rows_missing ?? 0) > 0);
  if (missing.length > 0) {
    const head = missing.slice(0, 3)
      .map((t) => `「${t.table}」缺 ${t.rows_missing} 行`).join('；');
    lines.push(`部分数据未能迁移：${head}${missing.length > 3 ? ` 等 ${missing.length} 项` : ''}`);
  }
  return lines;
}

export default function CarryDialog({
  candidate,
  others,
  open,
  onLater,
  onConfirmed,
}: {
  candidate: LegacyCandidate;
  /** 更早候选份数（卡上只留一行提示，不带不带在设置入口决定） */
  others: number;
  open: boolean;
  onLater: () => void;
  onConfirmed: () => void;
}) {
  const [step, setStep] = useState<Step>('card');
  const [pct, setPct] = useState(0);
  const [report, setReport] = useState<CarryReport | null>(null);
  const [gaps, setGaps] = useState<GapList | null>(null);
  const starting = useRef(false);
  const queryClient = useQueryClient();
  const { job } = useCarryStore();

  useEffect(() => {
    if (!open) {
      setStep('card');
      setPct(0);
      setReport(null);
      setGaps(null);
      starting.current = false;
    }
  }, [open]);

  // 缺口清单（c-carry-degrade-remigrate）：不完整结果态拉一次「旧版有、这版没有」
  // 实名清单；失败降级不展示（清单 SHALL NOT 阻塞任何迁移动作）
  useEffect(() => {
    const partial = step === 'result' && report != null
      && report.status === 'ok' && report.complete === false;
    if (!partial || !open) {
      setGaps(null);
      return;
    }
    let alive = true;
    api.get(`/backup/db-migration/gaps?filename=${encodeURIComponent(candidate.filename)}`,
      { quiet: true })
      .then((res: { code?: number; data?: GapList }) => {
        if (alive && res?.code === 0 && res.data) setGaps(res.data);
      })
      .catch(() => {});
    return () => { alive = false; };
  }, [step, report, open, candidate.filename]);

  // job 报告落位（progress 轮询由 carryStore 承载，这里只消费）
  useEffect(() => {
    if (step !== 'progress') return;
    if (job?.progress) {
      const p = job.progress;
      if (p.stage === 'transfer' && p.tables_total) {
        setPct(Math.round(((p.tables_done || 0) / p.tables_total) * 100));
      } else if (p.stage === 'verify') {
        setPct(100);
      }
    }
    if (job?.state === 'done' && job.report) {
      setReport(job.report);
      setStep('result');
      starting.current = false; // 评审修复：结果态复位——「重新带一次」不再被守卫吞掉
    } else if (job?.state === 'error' || job?.state === 'idle') {
      setReport((job.report ?? null) as CarryReport | null);
      setStep('result'); // 结果卡按「不完整/未完成」变体承接
      starting.current = false;
    }
  }, [step, job]);

  const start = async () => {
    if (starting.current) return;
    starting.current = true;
    resetCarryJob(); // 评审修复：清上一轮终态——否则进度态 effect 立即用旧 report 跳回结果
    setReport(null);
    setStep('progress');
    setPct(0);
    try {
      const res = await api.post('/backup/db-migration/start',
        { source_filename: candidate.filename }, { quiet: true });
      if (res.code !== 0) throw new Error(res.msg || '发起失败');
      watchCarryJob();
    } catch (e: unknown) {
      if ((e as { status?: number })?.status === 409) {
        // 单飞互斥：仅当「搬运任务在跑」才附着；备份/导出在跑则退回卡态提示——
        // 否则轮询对非 migration job 自停，锁定弹窗会永久卡住（评审修复）
        const attached = await attachCarryJob();
        if (attached) return;
        starting.current = false;
        setStep('card');
        toast.info('已有备份或导出任务在进行中，完成后再带');
        return;
      }
      starting.current = false;
      setStep('card');
      toast.error(e instanceof Error ? e.message : '发起失败，稍后可重试');
    }
  };

  /** 完成确认收尾。complete＝结果卡走的是完整变体按钮（不完整变体＝false）：
   *  c-carry-confirm-settle——完整确认即已阅（书架不留回执行）＋重查 Key 配置；
   *  不完整确认不算已阅：持续提醒行按既有义务承接，带外完成的回执仍走 ×。 */
  const confirmDone = (complete: boolean) => {
    finishDialog('carry'); // 放行队列（能力包弹窗此刻才可入场）
    onConfirmed();
    void queryClient.invalidateQueries({ queryKey: ['novels'] });
    if (complete) {
      void ackCarryReceipt(candidate.filename);
      void queryClient.invalidateQueries({ queryKey: queryKeys.authConfig });
    }
  };

  if (!open) return null;

  const m = candidate.manifest ?? null;
  const bookCount = m?.books_total ?? candidate.book_count ?? 0;
  const bookRows = (m?.books ?? []).map((b) => (
    <li key={b.name} style={{ display: 'flex', gap: 12, padding: '9px 14px', fontSize: 13 }}>
      <span style={{ flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', fontFamily: 'var(--font-display)' }}>{b.name}</span>
      <span style={{ color: 'var(--muted)', fontSize: 12 }} className="num">{fmtWords(b.words)}字</span>
    </li>
  ));
  const configRows = (m?.configs ?? []).map((c) => (
    <li key={c.name} style={{ display: 'flex', gap: 12, padding: '9px 14px', fontSize: 13 }}>
      <span style={{ flex: 1, fontFamily: 'var(--font-display)' }}>{c.name}</span>
    </li>
  ));
  const listStyle: React.CSSProperties = {
    listStyle: 'none', margin: '10px 0 0', padding: 0,
    border: '1px solid var(--line)', borderRadius: 'var(--radius, 9px)',
    background: 'var(--bg-deep, var(--bg))', overflow: 'hidden',
  };
  const secTitle = (label: string, meta: React.ReactNode) => (
    <h3 style={{ fontSize: 12, color: 'var(--muted)', margin: '12px 0 6px', fontWeight: 500 }}>
      <b style={{ color: 'var(--fg)', fontSize: 12.5, marginRight: 8 }}>{label}</b>{meta}
    </h3>
  );
  const wordsTotal = (m?.books ?? []).reduce((n, b) => n + b.words, 0);

  return (
    <Modal
      open={open}
      onClose={onLater} /* X/Esc＝稍后迁移同义（卡态收卡；结果态未确认离开＝仍占队列，常驻行接管） */
      locked={step === 'progress'} /* 进度期锁定（用户拍板「不让离开」）：X 禁用、Esc/遮罩失效 */
      width={460}
      title="迁移上一版的作品与模型配置"
    >
      {step === 'card' && (
        <div data-testid="carry-card">
          <p style={{ fontSize: 12.5, color: 'var(--muted)', margin: '0 0 4px' }}>
            检测到上一版中有以下内容可以迁移：
          </p>
          <section>
            {secTitle('作品', <><span className="num">{bookCount}</span> 本{wordsTotal > 0 && <> · <span className="num">{fmtWords(wordsTotal)}</span> 字</>}</>)}
            <ul style={listStyle}>{bookRows}</ul>
          </section>
          {m && (m.configs_total > 0) && (
            <section>
              {secTitle('模型配置', <><span className="num">{m.configs_total}</span> 条 · 含 API Key 与用量统计</>)}
              <ul style={listStyle}>{configRows}</ul>
            </section>
          )}
          {m && ((m.library_total ?? 0) > 0) && (
            <section>
              {secTitle('角色卡', <><span className="num">{m.library_total}</span> 张角色卡 · 含头像</>)}
            </section>
          )}
          {!m && candidate.book_count != null && candidate.book_count > 0 && (
            <p style={{ fontSize: 12, color: 'var(--muted)', margin: '6px 0 0' }}>
              模型配置将随作品一并迁移。
            </p>
          )}
          {others > 0 && (
            <p style={{ fontSize: 12, color: 'var(--muted)', margin: '8px 0 0' }}>
              另有更早的 <span className="num">{others}</span> 份数据，之后可在「账户 › 本机旧版本数据」里迁移。
            </p>
          )}
          <ul style={{ listStyle: 'none', margin: '14px 0 0', padding: 0, display: 'flex', flexDirection: 'column', gap: 10 }}>
            <li style={{ display: 'flex', gap: 10 }}>
              <b style={{ fontSize: 13, fontWeight: 500 }}>复制到新版本</b>
              <span style={{ fontSize: 12.5, color: 'var(--muted)' }}>点「立即迁移」后，作品与模型配置的副本会进入这一版。</span>
            </li>
            <li style={{ display: 'flex', gap: 10 }}>
              <b style={{ fontSize: 13, fontWeight: 500 }}>旧文件一个字不动</b>
              <span style={{ fontSize: 12.5, color: 'var(--muted)' }}>
                上一版的数据文件原位保留；{ASSISTANT_MIGRATION_BOUNDARY}
              </span>
            </li>
            <li style={{ display: 'flex', gap: 10 }}>
              <b style={{ fontSize: 13, fontWeight: 500 }}>Key 不用重新粘贴</b>
              <span style={{ fontSize: 12.5, color: 'var(--muted)' }}>模型配置连 Key 一起迁移；登录状态、字号等偏好本来就跟随本机。</span>
            </li>
          </ul>
          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 16 }}>
            <button className="btn" data-testid="carry-later" onClick={onLater}>稍后迁移</button>
            <button className="btn btn-primary" data-testid="carry-start" onClick={() => void start()}>
              立即迁移
            </button>
          </div>
        </div>
      )}

      {step === 'progress' && (
        <div data-testid="carry-progress">
          <div style={{ height: 6, background: 'var(--fg-soft)', borderRadius: 3, overflow: 'hidden', marginTop: 4 }}>
            <div style={{ height: '100%', background: 'var(--accent)', width: `${pct}%`, transition: 'width 0.4s ease' }} />
          </div>
          <p style={{ fontSize: 12.5, color: 'var(--muted)', margin: '12px 0 4px' }}>
            正在迁移…{job?.progress?.stage === 'transfer' && job.progress.tables_total
              ? ` 第 ${job.progress.tables_done ?? 0}/${job.progress.tables_total} 段`
              : ''}
          </p>
          <p style={{ fontSize: 12, color: 'var(--muted)', margin: '0 0 8px' }}>
            旧文件原样保留，一个字都不会动。迁移期间请保持本窗口开启，通常几秒钟完成；
            万一关了，下次打开会重新提示，已迁移的部分不会重复。
          </p>
          {/* 锁定态（用户拍板 10-08「不让离开」）：无取消、无收起出口 */}
        </div>
      )}

      {step === 'result' && report && (
        <div data-testid="carry-result">
          {report.status === 'ok' && report.complete !== false ? (
            <>
              <p style={{ fontSize: 15, fontFamily: 'var(--font-display)', fontWeight: 600, margin: '0 0 8px' }}>
                迁移完成
              </p>
              <p style={{ fontSize: 12.5, color: 'var(--muted)', margin: '0 0 4px' }}>
                作品与模型配置已就位——书架、设定、章节都在；模型配置连 Key 一起可用，不用重新粘贴。
              </p>
              {/* 书数取在场数（present）：重迁移幂等下「本次插入」恒 0，用户要的是总共迁移几本 */}
              <p style={{ fontSize: 12, color: 'var(--muted)', margin: '4px 0 0' }}>
                已迁移 <span className="num">{report.book_count_present ?? report.book_count_migrated ?? '?'}</span> 本书{m && m.configs_total > 0 && <> · <span className="num">{m.configs_total}</span> 条模型配置</>}；旧文件仍在原位置。{ASSISTANT_MIGRATION_BOUNDARY}
              </p>
              {(report.notes ?? []).filter((n) => !n.includes('API Key')).map((n) => (
                <p key={n} style={{ fontSize: 12, color: 'var(--muted)', margin: '4px 0 0' }}>{n}</p>
              ))}
            </>
          ) : (
            <>
              <p style={{ fontSize: 15, fontFamily: 'var(--font-display)', fontWeight: 600, margin: '0 0 8px' }}>
                迁移基本完成，有一项要留意
              </p>
              <div
                data-testid="carry-partial"
                style={{
                  margin: '8px 0 4px', padding: '10px 12px', fontSize: 12.5, lineHeight: 1.7,
                  border: '1px solid var(--warn)', background: 'var(--warn-soft)',
                  borderRadius: 9,
                }}
              >
                {report.status === 'ok' ? (
                  <>
                    {(carryGaps(report).length > 0
                      ? carryGaps(report)
                      : ['有内容没有完整迁入，旧版里可能仍有未迁移的内容。']
                    ).map((line) => (
                      <p key={line} style={{ margin: 0 }}>{line}</p>
                    ))}
                    {/* 缺口清单（c-carry-degrade-remigrate）：把「缺几行」落到作家
                        看得懂的实名内容；拉取失败不展示（不阻塞迁移） */}
                    {gaps && (gaps.books_total > 0 || gaps.configs_total > 0) && (
                      <div data-testid="carry-gap-list" style={{ margin: '8px 0 0' }}>
                        <p style={{ margin: '0 0 4px', fontWeight: 500 }}>旧版有、这一版还没有：</p>
                        <ul style={{ listStyle: 'none', margin: 0, padding: 0 }}>
                          {gaps.books.slice(0, 5).map((b) => (
                            <li key={b.name} style={{ margin: 0 }}>
                              《{b.name}》{b.words > 0 && <span className="num">（{fmtWords(b.words)}字）</span>}
                            </li>
                          ))}
                          {gaps.books_total > 5 && (
                            <li style={{ margin: 0 }}>…等 {gaps.books_total} 本作品</li>
                          )}
                          {gaps.configs.slice(0, 3).map((c) => (
                            <li key={c} style={{ margin: 0 }}>模型配置「{c}」</li>
                          ))}
                          {gaps.configs_total > 3 && (
                            <li style={{ margin: 0 }}>…等 {gaps.configs_total} 条配置</li>
                          )}
                        </ul>
                      </div>
                    )}
                    <p style={{ margin: '6px 0 0' }}>可以重新迁移，或用备份包恢复。</p>
                  </>
                ) : (
                  report.reason || '迁移没有完成——已迁移的部分不会重复，稍后可重新执行。'
                )}
              </div>
            </>
          )}
          {(report.dead_keys ?? 0) > 0 && (
            <p style={{ fontSize: 12, color: 'var(--muted)', margin: '8px 0 0' }}>
              其中 <span className="num">{report.dead_keys}</span> 条配置的 Key 未能自动迁移，需在「模型配置」里重新粘贴。
            </p>
          )}
          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 16 }}>
            {report.status === 'ok' && report.complete !== false ? (
              <>
                <button className="btn" onClick={() => window.dispatchEvent(new CustomEvent('legacy-migrate:open'))}>
                  查看旧文件
                </button>
                <button className="btn btn-primary" data-testid="carry-confirm" onClick={() => confirmDone(true)}>
                  好，开始写作
                </button>
              </>
            ) : (
              <>
                <button className="btn" data-testid="carry-confirm-partial" onClick={() => confirmDone(false)}>
                  先这样，开始写作
                </button>
                <button className="btn btn-primary" onClick={() => void start()}>
                  重新迁移
                </button>
              </>
            )}
          </div>
        </div>
      )}
      <AssistantMigrationPanel
        open={open}
        refreshKey={step}
        onRetry={() => void start()}
        retryDisabled={step === 'progress'}
      />
    </Modal>
  );
}
