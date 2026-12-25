/**
 * How the colony feels to the hand and the eye: every number of its motion, in one place.
 *
 * To make it "softer" or "quieter", change a number here and nothing else. Lengths are in bodies
 * (the size a familiar is drawn at), times in seconds unless named MS. Both themes use the same
 * springs: what moves here is shape and place, which change continuously in either theme
 * (00-design-language.md 3.7).
 */
export const FEEL = {
  // ── The pad's edge, following its members ──
  /** Stiffness of the pad's edge (1/s²). Larger: follows closer, feels harder. */
  SPRING_K: 120,
  /** Damping of the pad's edge. 1 never overshoots; smaller sways more. 0.55 overshoots ~12% and settles in two or three swings. */
  SPRING_ZETA: 0.55,
  /** How quickly the pad's middle follows its members (1/s): larger keeps closer, smaller drifts after. */
  PAD_FOLLOW: 16,

  // ── Living together ──
  /** Seconds between two strolls of an idle familiar (each picks its own, so they never go together). */
  WANDER_EVERY: [7, 15] as const,
  /** Seconds it stays where it strolled to, before going on or back. */
  WANDER_STAY: [3, 6] as const,
  /** The chance, having stayed, that it goes back to its own place. */
  WANDER_HOME: 0.45,
  /** How far it strolls from its place at most (shrunk further where another group is near). */
  WANDER_R: 0.34,
  /** How fast it strolls (bodies per second). */
  WANDER_SPEED: 0.3,
  /** Ground kept between two pads while strolling, room for their sway and overshoot. */
  GAP_KEEP: 0.16,
  /** The chance an idle familiar hops instead of strolling (half of those a small step aside). */
  IDLE_HOP: 0.3,
  /** Seconds between two hops of a busy one, in place. */
  BUSY_HOP_EVERY: [18, 40] as const,
  /** How high a hop goes. */
  HOP_H: 0.2,
  /** How far a hop aside goes at most. */
  HOP_STEP: 0.22,
  /** Crouch, in the air, landing and bouncing back (ms). */
  HOP_MS: [130, 340, 220] as const,
  /** How far the pad bulges where one lands. */
  HOP_BULGE: 0.045,
  /** How many stroll or hop at the same moment, at most (00-design-language.md 3.7, condition 4). */
  MAX_ACTIVE: 3,
  /** How much a pad sways on its own (share of its radius). 0: not at all. */
  WOBBLE_A: 0.024,
  /** The same for a group that waits for the user: a little more. */
  WOBBLE_ASK_A: 0.034,
  /** Seconds of one slow sway (each pad picks its own). */
  WOBBLE_T: [4, 7] as const,

  // ── Dragging one away ──
  /** Dragged this far from its place, a familiar tears from its pad and takes a small one of its own. */
  BREAK: 1.6,
  /** Back within this of its place (walking in or out), it joins its pad again. Nearer than BREAK, so it does not flicker at the edge. */
  REJOIN: 1.2,
  /** The radius of the small pad it takes along. */
  CARRY_R: 0.42,
  /** One dragged away that walks back joins again within this of anyone of its group. */
  REJOIN_NEAR: 1.25,

  // ── A drag counts: mass decides how fast, say decides where to ──
  /** Stiffness of the pull of each familiar to its cell when the group gathers (for mass 1). Larger: quicker. */
  PULL_K: 64,
  /**
   * Each kind of familiar: its mass (heavier starts slower and slides further), its top speed
   * (bodies per second) and damping (below 1 it overshoots a little before it comes to rest).
   */
  BODY: {
    /** A leader: ω ≈ 1.5/s, three bodies take about three seconds, overshooting ~16%. */
    lead: { mass: 28, vmax: 1.1, zeta: 0.5 },
    /** Everyone else: ω = 8/s, there at once, hardly overshooting. */
    member: { mass: 1, vmax: 3.2, zeta: 0.85 },
    /** A copy of another: lighter and quicker still. */
    clone: { mass: 0.7, vmax: 3.6, zeta: 0.9 },
    /** One asleep: a little heavier, slow to come back. */
    sleepy: { mass: 1.4, vmax: 1.1, zeta: 0.8 },
  },
  /**
   * Where a group gathers after a drag is weighed by "say", not by mass. Not dragged: a leader 3,
   * anyone else 1. Dragged and let go: one alone (not the leader) 0.4, so it walks back and the
   * group hardly moves (a group of four ~7%); two, 3 each (~60% of the way); 2 more for each more,
   * up to 7. A leader dragged has seven times the say of all the others together: the whole
   * group follows it (~87.5%).
   */
  SAY: { lead: 3, member: 1, heldOne: 0.4, heldMany: 3, heldStep: 2, heldCap: 7, leadHeld: 7 },
  /** Seconds a group waits after the last one of it was let go, before it gathers: time to drag a second, a third. */
  REGROUP_WAIT: 1.0,
  /** A group let go this near another (the gap between their nearest two, in bodies) moves up against it. */
  SNAP: 1.6,
  /** A press that moves less than this (pixels) is a click, not a drag. */
  DRAG_PX: 5,
  /** How far one press of an arrow key moves a group. */
  NUDGE: 0.3,

  // ── The gate: judged by where the familiar's body is, never by the pointer ──
  // How far the middle of its body is from the middle of the gate's mouth, in mouths: 1 is the mouth's rim.
  /** In once the middle of its body is within this. 1: exactly the mouth; larger lets it in earlier. */
  GATE_IN: 1,
  /** Out again beyond this. A little more than GATE_IN, so a hand that trembles at the rim does not make it flicker. */
  GATE_OUT: 1.18,
  /**
   * Picked up right above the gate, it hangs in the mouth by that alone (it hangs below the hand): it counts as brought
   * there once the hand went this far. Smaller: a nudge already sends it in; larger: it has to be taken further.
   */
  GATE_TAKEN: 0.5,
  /** The gate stirs once it comes within this. Larger: it answers from further away. */
  GATE_NEAR: 2.3,
  /** On the way to the gate, the small pad under one torn away shrinks from the second of these, and is gone at the first: the gate's frame would cut it in two. */
  GATE_BARE: [2.6, 3.6] as const,
  /** The gate lights up by how near it is: dark from the first of these on, fully lit at the second. */
  GATE_GLOW: [3.4, 1.1] as const,
  /** How large one in the mouth is drawn while still in the hand (share of its size): smaller looks deeper in. */
  GATE_SHRINK: 0.8,
  /** How far one in the mouth is drawn towards the middle of it, still in the hand. 0: it stays under the hand; 1: it snaps to the middle. */
  GATE_PULL: 0.35,
  /** How quickly those two come and go (1/s). */
  GATE_EASE: 16,
  /** Let go in the mouth: how long it takes to be drawn in, and to come out again (ms). */
  GATE_IN_MS: 460,
  GATE_OUT_MS: 420,
  /** Once it is in, how long until the user is asked (ms): the gate's own flash is seen before the page is dimmed. */
  GATE_ASK_MS: 340,
  /** How far it turns on the way in (degrees), and back on the way out. */
  GATE_SPIN: 200,
}

export type BodyKind = keyof typeof FEEL.BODY
