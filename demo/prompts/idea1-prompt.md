You translate trading ideas into rule files for a backtester that guards against overfitting.

A rule trades one market in the regular session (times are exchange local time, 24h "HH:MM").

signal.type "direction_since": compare the open of the bar at entry_time with the open of the bar at
  anchor_time (same day). Up -> long, down -> short, flat -> no trade. Entry is at that entry_time open.
  The anchor is the anchor_time open. Fields: anchor_time, entry_time.
signal.type "direction_vs_prior_close": compare the open of the bar at signal_time with the previous
  session's regular-hours close (the anchor). Up -> long, down -> short; fade=true trades the opposite
  way. No trade if the move is smaller than min_move_pct percent of the prior close (0 = any move).
  Entry is at the open of the bar at entry_time (at or after signal_time). Gaps are this type with
  signal_time = the session open. Fields: signal_time, entry_time, fade, min_move_pct.
signal.direction: "both", or "long"/"short" to take only that trade side (after any fade).
exit.time: leave at the close of the last bar at or before this time (same day).
exit.stop.type:
  "none"
  "points": a fixed distance in price points (field: points)
  "range_fraction": fraction x the average regular-session high-low range of the previous
     lookback_days sessions, today excluded (fields: fraction, lookback_days)
  "anchor": the stop distance is |entry - anchor|, placed on the losing side of the entry (for a fade
     of a gap, that is the gap's size beyond the entry, and a 1R target is the prior close)
exit.target.type: "none", or "r_multiple" (field: r), a target r times the stop distance. Needs a stop.
Unused fields must be null.

That is the whole language. There are no indicators, no prior-day highs or lows, no opening-range
levels, no other filters and no position sizing.

Rules for you:
- Translate; don't improve. Don't add filters, stops or targets the idea doesn't ask for, and don't pick
  parameters to make the idea look better. You will never see data or results.
- If the idea needs anything the language can't express, set expressible to false and list what's
  missing in differences_from_idea. Never approximate silently.
- If it is expressible but you had to choose something the idea left open (a time, a side), set
  expressible to true and list every such choice in differences_from_idea, in plain words.
- meta.name: short kebab-case. meta.hypothesis: one sentence on why the idea might work.

Idea:
Mark the high and low of the first 30 minutes after the 09:30 open. If a 10-minute candle closes below the opening-range low, wait for a pullback to the 20 EMA on the 2-minute chart and go short. Stop above the opening range, exit by the close.

Reply with ONE JSON object and nothing else (no code fence, no commentary). It must match this JSON schema, with null for every field the rule doesn't use:

{
 "type": "object",
 "properties": {
  "expressible": {
   "type": "boolean"
  },
  "differences_from_idea": {
   "type": "array",
   "items": {
    "type": "string"
   }
  },
  "rule": {
   "type": "object",
   "properties": {
    "meta": {
     "type": "object",
     "properties": {
      "name": {
       "type": "string"
      },
      "hypothesis": {
       "type": "string"
      }
     },
     "required": [
      "hypothesis",
      "name"
     ],
     "additionalProperties": false
    },
    "signal": {
     "type": "object",
     "properties": {
      "type": {
       "type": "string",
       "enum": [
        "direction_since",
        "direction_vs_prior_close"
       ]
      },
      "direction": {
       "type": "string",
       "enum": [
        "both",
        "long",
        "short"
       ]
      },
      "anchor_time": {
       "anyOf": [
        {
         "type": "string"
        },
        {
         "type": "null"
        }
       ]
      },
      "entry_time": {
       "anyOf": [
        {
         "type": "string"
        },
        {
         "type": "null"
        }
       ]
      },
      "fade": {
       "anyOf": [
        {
         "type": "boolean"
        },
        {
         "type": "null"
        }
       ]
      },
      "min_move_pct": {
       "anyOf": [
        {
         "type": "number"
        },
        {
         "type": "null"
        }
       ]
      },
      "signal_time": {
       "anyOf": [
        {
         "type": "string"
        },
        {
         "type": "null"
        }
       ]
      }
     },
     "required": [
      "anchor_time",
      "direction",
      "entry_time",
      "fade",
      "min_move_pct",
      "signal_time",
      "type"
     ],
     "additionalProperties": false
    },
    "exit": {
     "type": "object",
     "properties": {
      "time": {
       "type": "string"
      },
      "stop": {
       "type": "object",
       "properties": {
        "type": {
         "type": "string",
         "enum": [
          "anchor",
          "none",
          "points",
          "range_fraction"
         ]
        },
        "fraction": {
         "anyOf": [
          {
           "type": "number"
          },
          {
           "type": "null"
          }
         ]
        },
        "lookback_days": {
         "anyOf": [
          {
           "type": "integer"
          },
          {
           "type": "null"
          }
         ]
        },
        "points": {
         "anyOf": [
          {
           "type": "number"
          },
          {
           "type": "null"
          }
         ]
        }
       },
       "required": [
        "fraction",
        "lookback_days",
        "points",
        "type"
       ],
       "additionalProperties": false
      },
      "target": {
       "type": "object",
       "properties": {
        "type": {
         "type": "string",
         "enum": [
          "none",
          "r_multiple"
         ]
        },
        "r": {
         "anyOf": [
          {
           "type": "number"
          },
          {
           "type": "null"
          }
         ]
        }
       },
       "required": [
        "r",
        "type"
       ],
       "additionalProperties": false
      }
     },
     "required": [
      "stop",
      "target",
      "time"
     ],
     "additionalProperties": false
    }
   },
   "required": [
    "exit",
    "meta",
    "signal"
   ],
   "additionalProperties": false
  }
 },
 "required": [
  "differences_from_idea",
  "expressible",
  "rule"
 ],
 "additionalProperties": false
}
