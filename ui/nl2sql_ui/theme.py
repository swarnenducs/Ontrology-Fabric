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
.app-header {{
  background: linear-gradient(90deg, {PURPLE} 0%, {MAGENTA} 100%);
  color: #FFFFFF; border-radius: 12px; padding: 12px 18px;
}}
.app-header h2, .app-header p {{ color: #FFFFFF !important; margin: 0; }}
.env-badge {{
  display: inline-block; padding: 2px 10px; border-radius: 999px; font-size: 0.8em; font-weight: 600;
  background: #FFFFFF; color: {PURPLE}; margin-left: 8px;
}}
.env-badge.env-api {{
  background: rgba(255,255,255,0.2); color: #FFFFFF; border: 1px solid rgba(255,255,255,0.45);
}}
.env-picker {{
  margin: 8px 0 4px 0;
}}
.env-picker label, .env-picker span {{
  font-size: 0.85em;
}}
.api-activity {{
  font-family: ui-monospace, Consolas, monospace; font-size: 0.82em;
  color: {PURPLE}; background: #F6EEFA; border: 1px solid #D9BBE9;
  border-radius: 8px; padding: 8px 12px; margin: 4px 0 10px 0;
}}
.status-row {{ margin-top: 8px; display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }}
.status-pill {{
  display: inline-flex; align-items: center; gap: 6px; padding: 3px 10px; border-radius: 999px;
  font-size: 0.78em; font-weight: 600; background: rgba(255,255,255,0.18); color: #FFFFFF;
  border: 1px solid rgba(255,255,255,0.35);
}}
.status-pill .dot {{
  width: 8px; height: 8px; border-radius: 50%; display: inline-block;
}}
.status-ok .dot {{ background: #22C55E; box-shadow: 0 0 0 2px rgba(34,197,94,0.35); }}
.status-bad .dot {{ background: #EF4444; box-shadow: 0 0 0 2px rgba(239,68,68,0.35); }}
.status-ok {{ border-color: rgba(34,197,94,0.65); }}
.status-bad {{ border-color: rgba(239,68,68,0.65); }}
.context-meter {{ font-family: ui-monospace, Consolas, monospace; font-size: 0.85em; color: {PURPLE}; }}
"""
