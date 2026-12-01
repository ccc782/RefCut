# 60 分钟素材失败原因（第 95 轮）

素材：`v60.mp4`，640 段

| 状态 | 段数 | 占比 |
|---|---|---|
| aligned | 486 | 75.9% |
| partial | 112 | 17.5% |
| failed | 42 | 6.6% |

## failed 段标签分布（一段可多标签）

| 标签 | 段数 |
|---|---|
| coverage<50% | 42 |
| conf_missing | 30 |
| reason:no_viterbi_path | 30 |
| silence_ratio>50% | 12 |
| low_rate<2字/秒 | 12 |
| short_text<=3 | 11 |
| low_energy<-40dBFS | 4 |
| high_rate>6字/秒 | 1 |
| long_segment>15s | 1 |

## failed 段明细（前 25 条）

| # | 时间 | 字数 | 字/秒 | dBFS | 静音比 | 标签 | 文本 |
|---|---|---|---|---|---|---|---|
| 125 | 814.2–815.2 | {'supported': 11, 'ctc': 0, 'pseudo': 11, 'unsupported': 0, 'punctuation': 0, 'whitespace': 0} | 11.0 | -62.0 | 1.0 | high_rate>6字/秒, low_energy<-40dBFS, silence_ratio>50%, coverage<50%, conf_missing, reason:no_viterbi_path | 你这名字看着有点像剧本 |
| 126 | 815.2–823.2 | {'supported': 25, 'ctc': 10, 'pseudo': 15, 'unsupported': 0, 'punctuation': 0, 'whitespace': 3} | 3.12 | -23.8 | 0.675 | silence_ratio>50%, coverage<50% | 对啊 对啊 还有一点就是你的你的APP的名字 老板隐私了 |
| 128 | 832.2–838.6 | {'supported': 27, 'ctc': 5, 'pseudo': 22, 'unsupported': 0, 'punctuation': 0, 'whitespace': 2} | 4.22 | -23.1 | 0.367 | coverage<50% | 不是 我原本原本不叫这个名字 然后我事后了我才改了这个名字 |
| 306 | 2061.7–2069.8 | {'supported': 21, 'ctc': 1, 'pseudo': 20, 'unsupported': 0, 'punctuation': 0, 'whitespace': 4} | 2.6 | -25.6 | 0.309 | coverage<50% | 你拿去拿 拿个汤汤 拿个手包给过来 给你拿 给你拿 |
| 321 | 2159.8–2163.2 | {'supported': 4, 'ctc': 0, 'pseudo': 4, 'unsupported': 0, 'punctuation': 0, 'whitespace': 1} | 1.18 | -28.8 | 0.618 | low_rate<2字/秒, silence_ratio>50%, coverage<50%, conf_missing, reason:no_viterbi_path | 啊 多少啊 |
| 332 | 2245.4–2246.8 | {'supported': 2, 'ctc': 0, 'pseudo': 2, 'unsupported': 0, 'punctuation': 0, 'whitespace': 0} | 1.43 | -32.7 | 0.786 | short_text<=3, low_rate<2字/秒, silence_ratio>50%, coverage<50%, conf_missing, reason:no_viterbi_path | OK |
| 380 | 2450.4–2469.2 | {'supported': 9, 'ctc': 1, 'pseudo': 8, 'unsupported': 0, 'punctuation': 0, 'whitespace': 2} | 0.48 | -30.1 | 0.263 | low_rate<2字/秒, long_segment>15s, coverage<50% | 走这边 东坡店吧 23 |
| 382 | 2472.6–2474.6 | {'supported': 8, 'ctc': 0, 'pseudo': 8, 'unsupported': 0, 'punctuation': 0, 'whitespace': 0} | 4.0 | -43.0 | 0.725 | low_energy<-40dBFS, silence_ratio>50%, coverage<50%, conf_missing, reason:no_viterbi_path | 700万800万 |
| 383 | 2474.6–2480.6 | {'supported': 16, 'ctc': 0, 'pseudo': 16, 'unsupported': 0, 'punctuation': 0, 'whitespace': 2} | 2.67 | -44.3 | 0.8 | low_energy<-40dBFS, silence_ratio>50%, coverage<50%, conf_missing, reason:no_viterbi_path | 哥 这边还有个QQ8 我帮你扔地上了 |
| 384 | 2480.6–2484.6 | {'supported': 19, 'ctc': 0, 'pseudo': 19, 'unsupported': 0, 'punctuation': 0, 'whitespace': 3} | 4.75 | -27.6 | 0.525 | silence_ratio>50%, coverage<50%, conf_missing, reason:no_viterbi_path | 来来来 我走人 我走人就这 你帮哥带着弄一下 |
| 385 | 2484.6–2486.6 | {'supported': 6, 'ctc': 0, 'pseudo': 6, 'unsupported': 0, 'punctuation': 0, 'whitespace': 2} | 3.0 | -22.1 | 0.0 | coverage<50%, conf_missing, reason:no_viterbi_path | ok ok ok |
| 386 | 2486.6–2490.6 | {'supported': 9, 'ctc': 2, 'pseudo': 7, 'unsupported': 0, 'punctuation': 0, 'whitespace': 2} | 2.25 | -20.8 | 0.138 | coverage<50% | 哥 你跟我来这边呗 哥 |
| 387 | 2490.6–2492.6 | {'supported': 6, 'ctc': 0, 'pseudo': 6, 'unsupported': 0, 'punctuation': 0, 'whitespace': 0} | 3.0 | -25.2 | 0.175 | coverage<50%, conf_missing, reason:no_viterbi_path | 那我们来这边 |
| 388 | 2492.6–2498.6 | {'supported': 10, 'ctc': 1, 'pseudo': 9, 'unsupported': 0, 'punctuation': 0, 'whitespace': 1} | 1.67 | -21.2 | 0.167 | low_rate<2字/秒, coverage<50% | 你把包子拿下来 拿下来 |
| 414 | 2623.8–2625.8 | {'supported': 4, 'ctc': 0, 'pseudo': 4, 'unsupported': 0, 'punctuation': 0, 'whitespace': 0} | 2.0 | -29.1 | 0.8 | silence_ratio>50%, coverage<50%, conf_missing, reason:no_viterbi_path | OKOK |
| 416 | 2639.8–2641.8 | {'supported': 4, 'ctc': 0, 'pseudo': 4, 'unsupported': 0, 'punctuation': 0, 'whitespace': 0} | 2.0 | -27.3 | 0.5 | coverage<50%, conf_missing, reason:no_viterbi_path | OKOK |
| 439 | 2764.8–2766.8 | {'supported': 8, 'ctc': 3, 'pseudo': 5, 'unsupported': 0, 'punctuation': 0, 'whitespace': 1} | 4.0 | -28.0 | 0.425 | coverage<50% | 拿上吧 还没说有用 |
| 444 | 2780.8–2781.8 | {'supported': 5, 'ctc': 0, 'pseudo': 5, 'unsupported': 0, 'punctuation': 0, 'whitespace': 0} | 5.0 | -79.3 | 1.0 | low_energy<-40dBFS, silence_ratio>50%, coverage<50%, conf_missing, reason:no_viterbi_path | 我来拿着吧 |
| 462 | 2877.8–2880.8 | {'supported': 4, 'ctc': 0, 'pseudo': 4, 'unsupported': 0, 'punctuation': 0, 'whitespace': 0} | 1.33 | -33.1 | 0.95 | low_rate<2字/秒, silence_ratio>50%, coverage<50%, conf_missing, reason:no_viterbi_path | 背进去哥 |
| 466 | 2909.8–2912.8 | {'supported': 4, 'ctc': 1, 'pseudo': 3, 'unsupported': 0, 'punctuation': 0, 'whitespace': 0} | 1.33 | -29.0 | 0.083 | low_rate<2字/秒, coverage<50% | 我来人了 |
| 469 | 2923.8–2926.8 | {'supported': 9, 'ctc': 0, 'pseudo': 9, 'unsupported': 0, 'punctuation': 0, 'whitespace': 2} | 3.0 | -18.4 | 0.167 | coverage<50%, conf_missing, reason:no_viterbi_path | 背进去 背进去 放门了 |
| 472 | 2947.8–2949.8 | {'supported': 6, 'ctc': 0, 'pseudo': 6, 'unsupported': 0, 'punctuation': 0, 'whitespace': 0} | 3.0 | -27.2 | 0.1 | coverage<50%, conf_missing, reason:no_viterbi_path | OKOKOK |
| 494 | 3047.8–3048.8 | {'supported': 3, 'ctc': 0, 'pseudo': 3, 'unsupported': 0, 'punctuation': 0, 'whitespace': 0} | 3.0 | -19.5 | 0.0 | short_text<=3, coverage<50%, conf_missing, reason:no_viterbi_path | 换弹中 |
| 497 | 3053.8–3054.8 | {'supported': 2, 'ctc': 0, 'pseudo': 2, 'unsupported': 0, 'punctuation': 0, 'whitespace': 0} | 2.0 | -24.3 | 0.0 | short_text<=3, coverage<50%, conf_missing, reason:no_viterbi_path | 电刺 |
| 498 | 3056.8–3057.8 | {'supported': 2, 'ctc': 0, 'pseudo': 2, 'unsupported': 0, 'punctuation': 0, 'whitespace': 0} | 2.0 | -24.8 | 0.15 | short_text<=3, coverage<50%, conf_missing, reason:no_viterbi_path | 电刺 |

## partial 段标签分布（前 10 类）

- low_conf<0.35: 56
- low_rate<2字/秒: 51
- short_text<=3: 47
- silence_ratio>50%: 43
- low_energy<-40dBFS: 26
- high_rate>6字/秒: 9
- long_segment>15s: 5
- coverage<50%: 1
