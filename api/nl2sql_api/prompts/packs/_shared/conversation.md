{% if running_summary %}
<conversation_summary>
{{ running_summary }}
</conversation_summary>
{% endif %}
{% if recent_turns %}
<conversation>
{% for t in recent_turns %}
[{{ t.role }}] {{ t.content }}
{% endfor %}
</conversation>
{% endif %}