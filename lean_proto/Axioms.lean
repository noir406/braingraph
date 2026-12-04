/-!
  AbstractMap Lean 4 Pilot Axioms (Pure Lean 4 Core, zero Mathlib, zero `sorry`).
  Formalizes 4 structural bridges from D7:
    - B71: 存量自噬 / 分布塌缩 (Model Collapse) — with explicit premise breakers
    - B75: 基础概率翻转 / 假阳性淹没 (Base-Rate Fallacy)
    - B76: 辛普森悖论 / 聚合翻转 (Simpson's Paradox)
    - B78: 遍厉性破缺 / 乘性衰减与清零吸收壁 (Ergodicity Breaking)
-/

namespace AbstractMap

/-! ## B71: 存量自噬 / 分布塌缩 (Model Collapse) -/

structure RecursiveSystem where
  recursiveSelfSampling : Prop  -- P1: 下游递归采用自身旧输出作为下一代输入
  externalSourceCut     : Prop  -- P2: 外部原生新样本源头被切断
  unfilteredFeedback    : Prop  -- P3: 缺少外部硬验证拦截劣质输出回流

/-- B71 成立需要三条必要前提同时成立。 -/
def B71_Holds (s : RecursiveSystem) : Prop :=
  s.recursiveSelfSampling ∧ s.externalSourceCut ∧ s.unfilteredFeedback

/-- 阻断引理 1：若未递归吃自身旧输出，则 B71 严格不成立。 -/
theorem b71_refuted_by_no_self_sampling (s : RecursiveSystem)
    (h : ¬ s.recursiveSelfSampling) : ¬ B71_Holds s :=
  fun ⟨h1, _, _⟩ => h h1

/-- 阻断引理 2：若外部原生新样本持续注入（源头未断），则 B71 严格不成立（对应 Q5）。 -/
theorem b71_refuted_by_external_source (s : RecursiveSystem)
    (h : ¬ s.externalSourceCut) : ¬ B71_Holds s :=
  fun ⟨_, h2, _⟩ => h h2

/-- 阻断引理 3：若存在外部硬验证把关且未通过样本不回流，则 B71 严格不成立（对应 Q5）。 -/
theorem b71_refuted_by_hard_filter (s : RecursiveSystem)
    (h : ¬ s.unfilteredFeedback) : ¬ B71_Holds s :=
  fun ⟨_, _, h3⟩ => h h3

/-- Q5 反杀倒钩实例：AI 补丁占 95%，但有每天新硬件报错（¬P2）与实机黑盒筛选（¬P3）。 -/
def q5System : RecursiveSystem :=
  { recursiveSelfSampling := True
    externalSourceCut     := False
    unfilteredFeedback    := False }

theorem q5_b71_refuted : ¬ B71_Holds q5System :=
  b71_refuted_by_external_source q5System (fun h => h)


/-! ## B75: 基础概率翻转 / 假阳性淹没 (Base-Rate Fallacy) -/

structure ScreeningCase where
  truePos  : Nat  -- 检出的真阳性数
  falsePos : Nat  -- 正常样本中被误报的假阳性数

/-- 标红名单中假阳性压过真阳性（PPV < 50%），等价于 2 * TP < TP + FP。 -/
def B75_FalsePositivesDominate (c : ScreeningCase) : Prop :=
  2 * c.truePos < c.truePos + c.falsePos

theorem b75_of_fp_gt_tp (c : ScreeningCase) (h : c.truePos < c.falsePos) :
    B75_FalsePositivesDominate c := by
  unfold B75_FalsePositivesDominate
  omega

/-- 阻断引理：若真阳性不少于假阳性，则“假阳性淹没”不成立。 -/
theorem b75_refuted_of_tp_ge_fp (c : ScreeningCase) (h : c.falsePos ≤ c.truePos) :
    ¬ B75_FalsePositivesDominate c := by
  unfold B75_FalsePositivesDominate
  omega

/-- Q1 实例：10 万稿中真抄 100 篇（TP=100），正常 99,900 篇误报 1%（FP=999）。 -/
def q1Case : ScreeningCase := ⟨100, 999⟩

theorem q1_b75_holds : B75_FalsePositivesDominate q1Case :=
  b75_of_fp_gt_tp q1Case (by decide)

/-- 更强定量见证：Q1 中真抄袭占比甚至严格低于 1/10（10 * 100 < 100 + 999）。 -/
theorem q1_ppv_below_one_tenth : 10 * q1Case.truePos < q1Case.truePos + q1Case.falsePos := by
  decide


/-! ## B76: 辛普森悖论 / 聚合翻转 (Simpson's Paradox) -/

structure StratifiedComparison where
  -- A 在层 1、层 2 的成功数与总数
  a1  : Nat
  na1 : Nat
  a2  : Nat
  na2 : Nat
  -- B 在层 1、层 2 的成功数与总数
  b1  : Nat
  nb1 : Nat
  b2  : Nat
  nb2 : Nat

/-- 严格交叉乘法定义：A 在两层分别严格优于 B，但合并总率严格低于 B。 -/
def B76_SimpsonReversal (s : StratifiedComparison) : Prop :=
  (s.b1 * s.na1 < s.a1 * s.nb1) ∧
  (s.b2 * s.na2 < s.a2 * s.nb2) ∧
  ((s.a1 + s.a2) * (s.nb1 + s.nb2) < (s.b1 + s.b2) * (s.na1 + s.na2))

/-- Q2 实例：甲院危重 640/800 (80%)、轻症 196/200 (98%)；乙院危重 70/100 (70%)、轻症 855/900 (95%)。 -/
def q2Hospital : StratifiedComparison :=
  { a1 := 640, na1 := 800, a2 := 196, na2 := 200
    b1 := 70,  nb1 := 100, b2 := 855, nb2 := 900 }

theorem q2_b76_holds : B76_SimpsonReversal q2Hospital := by
  unfold B76_SimpsonReversal q2Hospital
  decide


/-! ## B78: 遍厉性破缺 / 乘性衰减与清零吸收壁 (Ergodicity Breaking) -/

structure MultiplicativeGamble where
  -- 公平硬币（1/2 概率）单期乘数用有理数 winNum/den 与 loseNum/den 表示
  winNum  : Nat
  loseNum : Nat
  den     : Nat
  hden    : 0 < den

/-- 系综单期期望严格大于 1：(winNum + loseNum) / (2 * den) > 1。 -/
def ensemblePositive (g : MultiplicativeGamble) : Prop :=
  2 * g.den < g.winNum + g.loseNum

/-- 个体典型时间路径（一胜一负乘积）严格衰减：winNum * loseNum < den^2。 -/
def timePathDecays (g : MultiplicativeGamble) : Prop :=
  g.winNum * g.loseNum < g.den * g.den

/-- 遍厉性破缺：群体单期期望为正，同时个体连乘典型路径严格衰减（包含 loseNum=0 的清零吸收壁）。 -/
def B78_ErgodicityBreaking (g : MultiplicativeGamble) : Prop :=
  ensemblePositive g ∧ timePathDecays g

/-- 特例引理：只要存在清零吸收壁（loseNum = 0）且群体期望为正，必然触发遍厉性破缺。 -/
theorem b78_of_ruin_barrier (g : MultiplicativeGamble)
    (hpos : ensemblePositive g) (hruin : g.loseNum = 0) :
    B78_ErgodicityBreaking g := by
  refine ⟨hpos, ?_⟩
  unfold timePathDecays
  rw [hruin, Nat.mul_zero]
  exact Nat.mul_pos g.hden g.hden

/-- 阻断引理：若个体时间路径本身不衰减（winNum * loseNum ≥ den^2），则乘性遍厉性破缺不成立。 -/
theorem b78_refuted_of_time_nondecay (g : MultiplicativeGamble)
    (h : g.den * g.den ≤ g.winNum * g.loseNum) :
    ¬ B78_ErgodicityBreaking g := by
  intro ⟨_, hdec⟩
  unfold timePathDecays at hdec
  omega

/-- Q3 实例：正面 ×1.5 (15/10)，反面 ×0.6 (6/10)，无需庄家黑箱即证明遍厉性破缺。 -/
def q3Coin : MultiplicativeGamble := ⟨15, 6, 10, by decide⟩

theorem q3_b78_holds : B78_ErgodicityBreaking q3Coin := by
  unfold B78_ErgodicityBreaking ensemblePositive timePathDecays q3Coin
  decide


/-! ## B78 (Generalized): 任意有限离散有理分布的遍厉性破缺（覆盖非对称概率 X1 与多档清零尾 X6） -/

structure DiscreteOutcome where
  pNum : Nat  -- 概率分子（分母为 probDen）
  mNum : Nat  -- 乘数分子（分母为 multDen）

structure DiscreteGamble where
  outcomes : List DiscreteOutcome
  probDen  : Nat
  multDen  : Nat
  hProbDen : 0 < probDen
  hMultDen : 0 < multDen

/-- 概率守恒检查：所有档位概率分子之和等于 probDen（防截断丢档）。 -/
def discreteProbSum (os : List DiscreteOutcome) : Nat :=
  os.foldl (fun acc o => acc + o.pNum) 0

def discreteProbValid (g : DiscreteGamble) : Prop :=
  discreteProbSum g.outcomes = g.probDen

/-- 群体单期算术期望严格大于 1：Σ (p_i * m_i) > probDen * multDen。 -/
def discreteEnsembleSum (os : List DiscreteOutcome) : Nat :=
  os.foldl (fun acc o => acc + o.pNum * o.mNum) 0

def discreteEnsemblePositive (g : DiscreteGamble) : Prop :=
  g.probDen * g.multDen < discreteEnsembleSum g.outcomes

/-- 个体时间路径精确乘积（按 probDen 期整数周期）：∏ m_i^(p_i) < multDen^probDen。 -/
def discreteCycleProd (os : List DiscreteOutcome) : Nat :=
  os.foldl (fun acc o => acc * (o.mNum ^ o.pNum)) 1

def discreteTimeDecays (g : DiscreteGamble) : Prop :=
  discreteCycleProd g.outcomes < g.multDen ^ g.probDen

/-- 通用有限离散分布的遍厉性破缺定义：概率守恒 ∧ 群体期望>1 ∧ 个体典型路径衰减。 -/
def B78_DiscreteErgodicityBreaking (g : DiscreteGamble) : Prop :=
  discreteProbValid g ∧ discreteEnsemblePositive g ∧ discreteTimeDecays g

/-- 阻断引理：若个体周期乘积 ≥ multDen^probDen（连乘不衰减），则遍厉性破缺不成立。 -/
theorem b78d_refuted_of_time_nondecay (g : DiscreteGamble)
    (h : g.multDen ^ g.probDen ≤ discreteCycleProd g.outcomes) :
    ¬ B78_DiscreteErgodicityBreaking g := by
  intro ⟨_, _, hdec⟩
  unfold discreteTimeDecays at hdec
  omega

/-- X1 实例：65% (13/20) ×1.41 (141/100)，35% (7/20) ×0.52 (52/100)。 -/
def x1Gamble : DiscreteGamble :=
  { outcomes := [⟨13, 141⟩, ⟨7, 52⟩]
    probDen := 20, multDen := 100
    hProbDen := by decide, hMultDen := by decide }

theorem x1_b78_holds : B78_DiscreteErgodicityBreaking x1Gamble := by
  unfold B78_DiscreteErgodicityBreaking discreteProbValid discreteProbSum
    discreteEnsemblePositive discreteEnsembleSum discreteTimeDecays discreteCycleProd x1Gamble
  decide

/-- X6 实例：50% (10/20) ×1.8，45% (9/20) ×0.8，5% (1/20) ×0（三档含清零尾）。 -/
def x6Gamble : DiscreteGamble :=
  { outcomes := [⟨10, 18⟩, ⟨9, 8⟩, ⟨1, 0⟩]
    probDen := 20, multDen := 10
    hProbDen := by decide, hMultDen := by decide }

theorem x6_b78_holds : B78_DiscreteErgodicityBreaking x6Gamble := by
  unfold B78_DiscreteErgodicityBreaking discreteProbValid discreteProbSum
    discreteEnsemblePositive discreteEnsembleSum discreteTimeDecays discreteCycleProd x6Gamble
  decide

end AbstractMap
