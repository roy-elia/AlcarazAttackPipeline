/**
 * The channel's fire ramp.
 *
 * Lives apart from any one component because the cinematic intro title and the
 * sign-off tag both wear it, and a second copy would drift the first time
 * either was tuned.
 */
export const RED = "#E8341C";
export const ORANGE = "#FF6A00";
export const GOLD = "#F5A623";
export const GOLD_HI = "#FFD978";
export const DEEP = "#7A1500";

/**
 * The ramp as a vertical text fill: pale gold at the top burning down to red.
 * Paint it with `background-clip: text` over a transparent colour.
 */
export const FIRE_TEXT_GRADIENT =
  `linear-gradient(180deg, #FFEFB0 0%, ${GOLD_HI} 20%, ${GOLD} 50%,` +
  ` ${ORANGE} 84%, ${RED} 100%)`;
