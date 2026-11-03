*** Settings ***
Library    Browser
Library    Dialogs
Library    String
Library    DateTime
Library    OperatingSystem
Resource   reader.resource

*** Variables ***
${BODY}     ${EMPTY}
${SUBJECT}    ${EMPTY}
${VISIBLE ACCOUNT EDITORS}  #输入框编辑组件
...    css=div.xmail-cmp-accounts-editor:visible

*** Keywords ***

Input Recepients  #输入接收人
    [Arguments]     ${recipients}
    Click   ${VISIBLE ACCOUNT EDITORS} >> nth=0  #点击第一行
    FOR    ${recipient}    IN    @{recipients}
        Click   ${VISIBLE ACCOUNT EDITORS} >> nth=0 >> input.cmp-account-input[aria-label="收件人"]
        Keyboard Input  #键盘输入接收者
        ...     type
        ...     ${recipient}

        Keyboard Key  #Escape关闭候选
        ...     press
        ...     Escape

        Keyboard Key  #回车确定
        ...     press
        ...     Enter

    END

Input CC Recipients
    [Documentation]     输入抄送收件人
    [Arguments]     ${ccrecipients}
    Click   ${VISIBLE ACCOUNT EDITORS} >> nth=1  #点击第二行
    FOR    ${ccrecipient}    IN    @{ccrecipients}
        Click   ${VISIBLE ACCOUNT EDITORS} >> nth=1 >> input.cmp-account-input[aria-label="收件人"]
        Keyboard Input  #键盘输入接收者
        ...     type
        ...     ${ccrecipient}

        Keyboard Key  #Escape关闭候选
        ...     press
        ...     Escape

        Keyboard Key  #回车确定
        ...     press
        ...     Enter

    END

Input BCC Recipients
    [Documentation]     输入密送收件人
    [Arguments]     ${bccrecipients}    ${is_cc}
    IF   ${is_cc}      #若有抄送行，则密送在第三行
        Click  ${VISIBLE ACCOUNT EDITORS} >> nth=2
        FOR    ${bccrecipient}    IN    @{bccrecipients}
            Click   ${VISIBLE ACCOUNT EDITORS} >> nth=2 >> input.cmp-account-input[aria-label="收件人"]
            Keyboard Input  #键盘输入接收者
            ...     type
            ...     ${bccrecipient}

            Keyboard Key  #Escape关闭候选
            ...     press
            ...     Escape

            Keyboard Key  #回车确定
            ...     press
            ...     Enter
        END
    ELSE        #反之在第二行
         Click  ${VISIBLE ACCOUNT EDITORS} >> nth=1
         FOR    ${bccrecipient}    IN    @{bccrecipients}
            Click   ${VISIBLE ACCOUNT EDITORS} >> nth=1 >> input.cmp-account-input[aria-label="收件人"]
            Keyboard Input  #键盘输入接收者
            ...     type
            ...     ${bccrecipient}

            Keyboard Key  #Escape关闭候选
            ...     press
            ...     Escape

            Keyboard Key  #回车确定
            ...     press
            ...     Enter
        END
    END

Input Topic  #输入主题
    [Arguments]  ${subject}

    Set Suite Variable   ${SUBJECT}  ${subject}

    Fill Text  #填写主题
    ...     css=input[aria-label="主题"]
    ...     ${subject}


Input Body  #输入内容
    [Arguments]  ${body}

    Set Suite Variable   ${BODY}  ${body}

    Fill Text  #填写内容
    ...     css=div[aria-label="输入正文"]
    ...     ${body}

Check Input  #检查输入
    [Arguments]     ${recipients}  ${subject}  ${body}
    Should Not Be Empty   ${recipients}

    FOR    ${recipient}    IN    @{recipients}
        Should Not Be Empty    ${recipient}
        Should Contain
        ...    ${recipient}
        ...    @
        ...    msg=收件人邮箱格式错误：${recipient}
    END

    Should Not Be Empty   ${subject}
    Should Not Be Empty   ${body}

Input Mail  #填写邮件
    [Arguments]  ${recipients}  ${subject}  ${body}
    Input Recepients  ${recipients}
    Input Topic   ${subject}
    Input Body   ${body}

Insert Link
    [Documentation]     插入链接
    [Arguments]     ${link_name}    ${link}
    Fill Text
    ...     css=input.ui-input-element[placeholder="输入文本"]
    ...     ${link_name}

    Keyboard Key
    ...     press
    ...     Enter

    Fill Text
    ...     css=input.ui-input-element[placeholder="粘贴或输入链接"]
    ...     ${link}

    Keyboard Key
    ...     press
    ...     Enter
    #确定
    Click   css=div.xmail-ui-btn.ui-btn-size36.ui-btn-border.ui-btn-them-blue.ui-dialog-footer-btn >> div.ui-btn-text:text-is("确定")

Insert Multiple Links
    [Documentation]     插入多个链接
    [Arguments]    ${links}

    FOR    ${link_item}    IN    @{links}
        ${link_name}=    Set Variable    ${link_item}[name]
        ${link_url}=     Set Variable    ${link_item}[url]

        IF    $link_name and $link_url and str($link_name).strip() and str($link_url).strip()
            Click Insert Button
            Click Link Button
            Insert Link
            ...    ${link_name}
            ...    ${link_url}
        END

        Keyboard Key        #换行
        ...     press
        ...     Enter
    END

Insert Local Image
    [Documentation]     插入本地图片
    [Arguments]     ${image_path}
    #图片需要存在
    File Should Exist
    ...    ${image_path}
    ...    msg=需要插入的图片不存在：${image_path}
    #上传promise，当需要上传文件时传输
    ${upload_promise}=    Promise To Upload File
    ...    ${image_path}
    #插入图片
    Click Image Button
    # 等待浏览器接收图片文件。
    Wait For
    ...    ${upload_promise}
    # 等待图片出现在邮件正文中。
    Wait For Elements State
    ...    css=div[aria-label="输入正文"] img
    ...    attached
    ...    timeout=10s

Insert Attachment
    [Documentation]     插入附件
    [Arguments]     ${attachment_path}
    #附件需要存在
    File Should Exist
    ...    ${attachment_path}
    ...    msg=需要插入的附件不存在：${attachment_path}
    #上传promise，当需要上传文件时传输
    ${upload_promise}=    Promise To Upload File
    ...    ${attachment_path}
    #插入附件
    Click Attachment Button
    # 等待浏览器接收附件文件。
    Wait For
    ...    ${upload_promise}

Check BodyOrDraft  #检查内容
    #检查是否主题一致

    ${actual_subject}=    Get Property
    ...     css=input[aria-label="主题"]
    ...     value

    ${actual_body}=     Get Text
    ...     css=div[aria-label="输入正文"]

    Should Be Equal   ${actual_subject}    ${SUBJECT}
    Should Contain
    ...     ${actual_body}
    ...     ${BODY}
    ...     strip_spaces=true
    ...     collapse_spaces=true

SaveDraft  #保存草稿
    Wait Until Keyword Succeeds  #30s内每0.5s检查一次是否保存完毕
    ...     5s
    ...     200ms
    ...     Check BodyOrDraft
    #点击保存按钮
    Sleep   1.5s
    Click   css=div.close-btn[style="margin-left: 8px;"]

Check Time  #检查时间格式是否正确
    [Arguments]    ${date}    ${hour}    ${minute}
    Should Match Regexp
    ...    ${date}
    ...    ^[0-9]{4}年[0-9]{1,2}月[0-9]{1,2}日$
    ...    msg=日期格式错误，应为XXXX年XX月XX日，例如2026年9月29日

    # 检查日期是否真实存在。
    Convert Date
    ...    ${date}
    ...    date_format=%Y年%m月%d日
    #先转换为字符串
    ${hour_source}=      Convert To String    ${hour}
    ${minute_source}=    Convert To String    ${minute}

    Should Match Regexp
    ...    ${hour_source}
    ...    ^[0-9]{1,2}$
    ...    msg=小时必须是0到23之间的整数

    Should Match Regexp
    ...    ${minute_source}
    ...    ^[0-9]{1,2}$
    ...    msg=分钟必须是0到59之间的整数
    #转换时间为整数
    ${hour_number}=      Convert To Integer    ${hour_source}
    ${minute_number}=    Convert To Integer    ${minute_source}

    Should Be True
    ...    0 <= ${hour_number} <= 23
    ...    msg=小时超出范围，必须是0到23

    Should Be True
    ...    0 <= ${minute_number} <= 59
    ...    msg=分钟超出范围，必须是0到59

Select Correct Time  #选择正确的发送时间
    [Arguments]     ${date}  ${hour}  ${minute}
    Press Keys  #全选
    ...     css=input.cmp-date-picker-input
    ...     Control+A

    Fill Text  #输入日期
    ...     css=input.cmp-date-picker-input
    ...     ${date}

    Fill Text  #输入小时
    ...     css=input.cmp-time-picker-input.cmp-time-picker-minute-input
    ...     ${hour}

    Fill Text  #输入分钟
    ...     css=input.cmp-time-picker-input >> nth=1
    ...     ${minute}

    Click   css=div.ui-btn-text:text-is("确定"):visible

Click Write Button  #点击写信按钮
    Click   css=div.frame-sidebar-compose-btn[data-a11y="button"]

Click CC Button     #点击抄送按钮
    Click   css=div.receiver-btns >> nth=0 >> div.ui-btn-text:text-is("抄送"):visible

Click BCC Button    #点击密送按钮
    Click   css=div.receiver-btns >> nth=0 >> div.ui-btn-text:text-is("密送"):visible

Click Send Separately Button    #点击分别发送按钮
    Click   css=div.receiver-btns >> nth=0 >> div.ui-btn-text:text-is("分别发送"):visible

Click Insert Button   #点击插入按钮
    Click   css=div.ui-btn-text:text-is("插入"):visible

Click Link Button   #点击链接按钮
    Click   css=div.ui-panel-item-content:text-is("链接"):visible

Click Image Button    #点击图片按钮
    Click   css=div.ui-btn-text:text-is("图片"):visible

Click Send Setting  #点击发送设置按钮
    Click   css=div.ui-btn-text:text-is("发信设置")

Click Custom Send Time  #点击自定义发送时间按钮
    Click   css=div.ui-panel-item-content:text-is("自定义时间发送…")

Click Attachment Button     #点击附件按钮
    Click   css=div.ui-split-btn-text:text-is("附件")

Click Send Button  #点击发送按钮
    Click   css=div.xmail-ui-btn[data-a11y="button"]




