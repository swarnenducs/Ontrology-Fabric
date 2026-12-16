"""White + purple / magenta theme (user request; colours estimated from the reference image, IMPLEMENTATION_NOTES §4j).

Change ``PURPLE`` / ``MAGENTA`` here when the exact brand codes are known; the palettes below are derived
by hand (50 lightest .. 950 darkest) around them.
"""
from __future__ import annotations

import gradio as gr

PURPLE = "#7B2FA0"
MAGENTA = "#C0137A"

purple = gr.themes.Color(c50="#F6EEFA", c100="#ECDDF4", c200="#D9BBE9", c300="#C196DA", c400="#A466C6",
                         c500="#8F45B4", c600=PURPLE, c700="#662689", c800="#511E6D", c900="#3E1754",
                         c950="#280E37", name="brand_purple")
magenta = gr.themes.Color(c50="#FDEEF6", c100="#FAD7EA", c200="#F4ADD3", c300="#EC7DB8", c400="#DE4597",
                          c500="#CE2186", c600=MAGENTA, c700="#9C0F63", c800="#7A0C4E", c900="#5C093B",
                          c950="#3B0526", name="brand_magenta")


def theme() -> gr.themes.Base:
    return gr.themes.Soft(primary_hue=purple, secondary_hue=magenta, neutral_hue=gr.themes.colors.gray).set(
        body_background_fill="#FFFFFF",
        block_background_fill="#FFFFFF",
        button_primary_background_fill=f"linear-gradient(90deg, {PURPLE}, {MAGENTA})",
        button_primary_background_fill_hover=f"linear-gradient(90deg, #662689, #9C0F63)",
        button_primary_text_color="#FFFFFF",
        button_secondary_border_color=PURPLE,
        button_secondary_text_color=PURPLE,
        color_accent=MAGENTA,
        link_text_color=PURPLE,
    )


CSS = f"""
/* Copilot / Claude-style chat: white page, one centred conversation column, quiet chrome. */
body, .gradio-container {{ background: #FFFFFF !important; }}
.main-col {{ max-width: 1060px; margin: 0 auto !important; width: 100%; }}

/* slim top bar */
.app-header {{ padding: 4px 2px 10px 2px !important; border-bottom: 1px solid #ECDDF4; margin-bottom: 6px; }}
.app-header h2 {{ font-size: 1.15rem !important; margin: 0 0 2px 0 !important; color: {PURPLE} !important;
  display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }}
.app-header p {{ margin: 0 !important; color: #6B6280 !important; font-size: 0.85rem; }}
.env-badge {{ display: inline-block; padding: 1px 9px; border-radius: 999px; font-size: 0.72rem; font-weight: 600;
  background: #F6EEFA; color: {PURPLE}; border: 1px solid #D9BBE9; }}
.env-badge.env-api {{ background: #FFFFFF; }}
.status-row {{ margin-top: 4px; display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }}
.status-pill {{ display: inline-flex; align-items: center; gap: 5px; padding: 1px 8px; border-radius: 999px;
  font-size: 0.72rem; font-weight: 600; background: #FAFAFB; color: #4A4458; border: 1px solid #E7E3EE; }}
.status-pill .dot {{ width: 7px; height: 7px; border-radius: 50%; display: inline-block; }}
.status-ok .dot {{ background: #22C55E; }}
.status-bad .dot {{ background: #EF4444; }}

/* conversation */
.chat {{ border: none !important; box-shadow: none !important; background: transparent !important; }}
.chat .message-row {{ margin: 6px 0 !important; }}
.chat .message.user, .chat [data-testid="user"] {{ background: #F6EEFA !important; border: none !important;
  border-radius: 18px !important; }}
.chat .message.bot, .chat [data-testid="bot"] {{ background: #FFFFFF !important; border: 1px solid #EFEAF4 !important;
  border-radius: 14px !important; max-width: 100% !important; }}
.chat .prose {{ font-size: 0.95rem; line-height: 1.55; }}
.chat .prose h3 {{ color: {PURPLE}; }}

/* tables inline under the answer: scroll inside the bubble, sticky header, zebra rows */
.chat table {{ display: block; max-height: 460px; overflow: auto; border-collapse: collapse; width: max-content;
  max-width: 100%; font-size: 0.86rem; margin: 6px 0 2px 0; border: 1px solid #E7E3EE; border-radius: 10px; }}
.chat thead th {{ position: sticky; top: 0; background: #F6EEFA; color: #3E1754; font-weight: 600;
  padding: 6px 10px !important; border-bottom: 1px solid #D9BBE9; white-space: nowrap; }}
.chat tbody td {{ padding: 5px 10px !important; border-bottom: 1px solid #F1EEF5; white-space: nowrap; }}
.chat tbody tr:nth-child(even) td {{ background: #FCFAFE; }}
.table-foot {{ color: #6B6280; font-size: 0.78rem; }}
.req-tag {{ color: #A39BB3; font-size: 0.7rem; font-family: ui-monospace, Consolas, monospace; }}

/* draft email card */
.email-card {{ border: 1px solid #D9BBE9; border-radius: 12px; background: #FCFAFE; margin-top: 4px; }}
.email-head {{ padding: 10px 14px; border-bottom: 1px solid #ECDDF4; color: #3E1754; }}
.email-body {{ padding: 12px 14px; line-height: 1.6; }}

/* composer */
.composer {{ border: 1px solid #D9BBE9 !important; border-radius: 18px !important; padding: 6px 6px 6px 12px !important;
  box-shadow: 0 4px 16px rgba(123, 47, 160, 0.08) !important; background: #FFFFFF !important; }}
.composer textarea {{ border: none !important; box-shadow: none !important; font-size: 0.98rem !important; }}
.composer button {{ border-radius: 14px !important; }}
.options button {{ border-radius: 999px !important; }}
.actions {{ gap: 6px !important; }}
.actions button {{ background: #FFFFFF !important; border: 1px solid #E7E3EE !important; color: #4A4458 !important;
  border-radius: 999px !important; font-size: 0.8rem !important; }}
.details {{ border: 1px solid #EFEAF4 !important; border-radius: 12px !important; }}

/* sidebar */
.side .history label {{ font-size: 0.85rem; }}
.api-activity {{ font-family: ui-monospace, Consolas, monospace; font-size: 0.78em; color: {PURPLE};
  background: #F6EEFA; border: 1px solid #D9BBE9; border-radius: 8px; padding: 6px 10px; }}
.context-meter {{ font-family: ui-monospace, Consolas, monospace; font-size: 0.78em; color: {PURPLE}; }}
"""
CSS += """
/* notice labels (no icons) */
.notice { display: inline-block; padding: 0 8px; margin-right: 4px; border-radius: 6px; font-size: 0.78rem;
  font-weight: 600; background: #F6EEFA; color: #511E6D; border: 1px solid #D9BBE9; }
.notice-warning { background: #FFF7E6; color: #8A5A00; border-color: #F5D9A0; }
.notice-error { background: #FDECEC; color: #9B1C1C; border-color: #F5B5B5; }
"""
CSS += """
/* every row in Excel: a file chip in the answer */
.file-chip { display: inline-block; padding: 2px 10px; margin-right: 6px; border-radius: 8px; font-weight: 600;
  background: #F6EEFA; color: #511E6D; border: 1px solid #D9BBE9; }
"""
CSS += """
/* numbers right-aligned: markdown marks them with align=right / text-align:right; Gradio's table CSS wins otherwise */
.chat td[align="right"], .chat th[align="right"], .chat td[style*="right"], .chat th[style*="right"] {
  text-align: right !important; font-variant-numeric: tabular-nums; }
"""
