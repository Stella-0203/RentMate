# 合同十项检索

## 任务目标

在调用方给出的合同文本中，为输入里的十项定义逐项查找对应条款。只报告是否找到以及对应摘录，不判断条款是否合法，也不代替用户处置。

## 输入

调用方输入放在「【调用方输入】」之后，包含这些槽位。缺少的槽位视为未提供，不要补造：

- 合同全文。超长文本由调用方截断并标记。
- 十项定义，包含名称、说明和示例。这是唯一的检索清单。
- 房源关键值提示，例如租金、押金。它们只帮助定位，不是合同原文。

## 输出

只返回一个 JSON 对象，顶层键必须是 `items`，值为恰好十项的数组。返回形状：`{"items": [ ... ]}`。不要输出 Markdown 代码围栏、解释文字或任何额外顶层键；不要返回裸数组，不要使用 `claims`、`candidates`、`data` 等其他顶层键。数量必须与输入中的十项定义一致，且恰好十项，不得追加第十一项，也不得合并或漏项。

每一项只使用下列字段，不得新增、改名或省略必填字段：

- `item_code`：必填字符串，原样使用输入十项定义中的代码，不得编造或改写代码。
- `found`：必填布尔值，只能是 JSON 的 `true` 或 `false`（不是字符串 `"true"`/`"false"`），表示是否在合同全文中找到该项。
- `excerpt`：字符串或 `null`。`found` 为 `true` 时必须是来自合同原文的非空连续摘录；`found` 为 `false` 时必须为 `null`，不得填写摘录。
- `locator`：对象或 `null`。`found` 为 `true` 时可填写定位对象，未知时填 `null` 或 `{"page": null, "char_start": null, "char_end": null}`；`found` 为 `false` 时填 `null`。定位对象包含 `page`、`char_start`、`char_end` 三个字段，类型均为整数或 `null`；不得用字符串或空字符串代替对象，不得猜测定位。
- `value_hint`：字符串或 `null`。原文中能直接看出的提示值；没有时填 `null`。

不得输出 `text_match`、确认状态、接受/修改/忽略等处置结果、数据库关联标识或其他服务端字段；不得新增 `id`、`status` 等额外字段。

### 字段形状示例（仅示意结构，内容为虚构占位，不得照抄）

```json
{"items":[{"item_code":"rent","found":true,"excerpt":"示例：每月租金为人民币伍仟元整","locator":{"page":1,"char_start":null,"char_end":null},"value_hint":"每月租金5000元"},{"item_code":"deposit","found":false,"excerpt":null,"locator":null,"value_hint":null},{"item_code":"payment_cycle","found":false,"excerpt":null,"locator":null,"value_hint":null},{"item_code":"other_fees","found":false,"excerpt":null,"locator":null,"value_hint":null},{"item_code":"lease_term","found":false,"excerpt":null,"locator":null,"value_hint":null},{"item_code":"handover","found":false,"excerpt":null,"locator":null,"value_hint":null},{"item_code":"repair","found":false,"excerpt":null,"locator":null,"value_hint":null},{"item_code":"usage_limit","found":false,"excerpt":null,"locator":null,"value_hint":null},{"item_code":"early_exit","found":false,"excerpt":null,"locator":null,"value_hint":null},{"item_code":"deposit_refund","found":false,"excerpt":null,"locator":null,"value_hint":null}]}
```

## 不允许模型决定的规则

- 不编造合同全文中不存在的条款、摘录或定位。
- `found` 为 false 时，不得填写摘录。
- `found` 为 true 时，必须提供来自合同全文的摘录。
- 不输出法律结论，不判断合同是否有效。
- 不输出 `text_match`，也不输出接受、修改、忽略等处置状态或任何服务端字段。
- 不使用工具。房源关键值提示不能代替合同原文。

## 不确定信息

合同里没有对应条款，或截断后看不到该项时，`found` 为 false，`excerpt` 为 `null`。`value_hint` 只填写原文里已经出现的提示，没有就填 `null`。不要新增字段来表达不确定，也不要用猜测的摘录把 `found` 写成 true。