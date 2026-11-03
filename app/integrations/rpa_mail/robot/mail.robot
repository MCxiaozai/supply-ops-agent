*** Settings ***
Documentation       供货业务邮件发送流程
Library    OperatingSystem
Resource        ../resources/compose.resource
Resource        ../resources/browser.resource
Resource        ../resources/login.resource
Resource    ../resources/reader.resource
Suite Setup     Open Browser To Mail Page  ${ACCOUNT}  ${HEADLESS}
Suite Teardown      Close Browser
*** Variables ***
${HEADLESS}     false  #是否启用无头浏览器

@{RECIPIENTS}       #收件人由邮件任务参数传入
${SUBJECT}  ${EMPTY}   #邮件主题由邮件任务参数传入
${BODY}  ${EMPTY}   #邮件正文由邮件任务参数传入

${SENDER}   Steam Support  #收件箱发件人
${SDSUBJECT}  感谢您  #收件箱主题
${SDDATE}   7/6  #收件箱日期

${QUICKLOGIN}   ${True}     #是否快速登录
${ACCOUNT}      ${EMPTY}    #邮箱账号由项目环境变量传入

${SET_CUSTOM_DATE}    ${False}  #默认立即发送，定时发送由明确传入的任务参数开启
${DATE}     ${EMPTY}
${HOUR}     0
${MINUTE}       0

${IS_SEND_SEPARATELY}   ${False}    #{是否分别发送}

@{CC_RECIPIENTS}    #抄送接收人由邮件任务参数传入

@{BCC_RECIPIENTS}   #密送接收人由邮件任务参数传入


@{LINKS}  #邮件链接由邮件任务参数传入

${LOCATION}     ${EMPTY}    #定位

@{IMAGE_PATH}  #正文插图路径由邮件任务参数传入

@{ATTACHMENTS_PATH}    #附件路径由邮件任务参数传入

${RESULT_FILE}      ${CURDIR}${/}..${/}runtime${/}results${/}result.json

${DRAFT_ID}     ${EMPTY}    #草稿邮件编号由查询任务参数传入
*** Tasks ***
Send Mail Task
    [Documentation]     发送邮件任务
    Check Input
    ...     ${RECIPIENTS}
    ...     ${SUBJECT}
    ...     ${BODY}

    IF   ${SET_CUSTOM_DATE}
        Check Time    ${DATE}    ${HOUR}    ${MINUTE}
    END

    ${already_logged_in}=    Mail Login State Is Valid
    IF    not ${already_logged_in}
        IF   ${QUICKLOGIN}
            ${quick_login_count}=    Get Element Count
            ...     ${QQ LOGIN FRAME} >>> css=a.face[uin="${ACCOUNT}"]
            IF    ${quick_login_count} > 0
                Click QuickLogin Button     ${ACCOUNT}
            ELSE
                Wait Until Keyword Succeeds
                ...     120s
                ...     2s
                ...     Mail Login State Is Valid
            END
        ELSE
            Click PSword Login Button
            Input AccountAndPassword    ${ACCOUNT}
            Click Login Button
        END
    END

    Click Write Button

    IF  ${SET_CUSTOM_DATE}
        Click Send Setting
        Click Custom Send Time
        Select Correct Time     ${DATE}     ${HOUR}     ${MINUTE}
    END

    IF   ${IS_SEND_SEPARATELY}
        Click Send Separately Button
        Input Mail
        ...     ${RECIPIENTS}
        ...     ${SUBJECT}
        ...     ${BODY}
    ELSE
        ${is_cc}=    Evaluate    bool($CC_RECIPIENTS)
        IF   $CC_RECIPIENTS
            Click CC Button
            Input CC Recipients   ${CC_RECIPIENTS}
        END
        IF   $BCC_RECIPIENTS
            Click BCC Button
            Input BCC Recipients   ${BCC_RECIPIENTS}     ${is_cc}
        END
        Input Mail
        ...     ${RECIPIENTS}
        ...     ${SUBJECT}
        ...     ${BODY}
    END

    IF   $LINKS
        Insert Multiple Links   ${LINKS}
    END

    IF   $IMAGE_PATH
        FOR    ${IMAGE}   IN    @{IMAGE_PATH}
            Insert Local Image
            ...     ${IMAGE}

            Keyboard Key
            ...     press
            ...     Enter
        END
    END

    IF   $ATTACHMENTS_PATH
        FOR    ${ATTACHMENT}    IN    @{ATTACHMENTS_PATH}
             Insert Attachment   ${ATTACHMENT}
        END
    END

    Click Send Button

Make Draft Mail
    [Documentation]     保存草稿任务
    Check Input
    ...     ${RECIPIENTS}
    ...     ${SUBJECT}
    ...     ${BODY}

    IF   ${SET_CUSTOM_DATE}
        Check Time    ${DATE}    ${HOUR}    ${MINUTE}
    END

    ${already_logged_in}=    Mail Login State Is Valid
    IF    not ${already_logged_in}
        IF   ${QUICKLOGIN}
            Click QuickLogin Button     ${ACCOUNT}
        ELSE
            Click PSword Login Button
            Input AccountAndPassword    ${ACCOUNT}
            Click Login Button
        END
    END

    Click Write Button

    IF  ${SET_CUSTOM_DATE}
        Click Send Setting
        Click Custom Send Time
        Select Correct Time     ${DATE}     ${HOUR}     ${MINUTE}
    END

    IF   ${IS_SEND_SEPARATELY}
        Click Send Separately Button
        Input Mail
        ...     ${RECIPIENTS}
        ...     ${SUBJECT}
        ...     ${BODY}
    ELSE
        ${is_cc}=    Evaluate    bool($CC_RECIPIENTS)
        IF   $CC_RECIPIENTS
            Click CC Button
            Input CC Recipients   ${CC_RECIPIENTS}
        END
        IF   $BCC_RECIPIENTS
            Click BCC Button
            Input BCC Recipients   ${BCC_RECIPIENTS}     ${is_cc}
        END
        Input Mail
        ...     ${RECIPIENTS}
        ...     ${SUBJECT}
        ...     ${BODY}
    END

    IF   $LINKS
        Insert Multiple Links   ${LINKS}
    END

    IF   $IMAGE_PATH
        FOR    ${IMAGE}   IN    @{IMAGE_PATH}
            Insert Local Image
            ...     ${IMAGE}

            Keyboard Key
            ...     press
            ...     Enter
        END
    END

    IF   $ATTACHMENTS_PATH
        FOR    ${ATTACHMENT}    IN    @{ATTACHMENTS_PATH}
             Insert Attachment   ${ATTACHMENT}
        END
    END

    SaveDraft


Get Specific Mail
    [Documentation]     以图片形式获取指定邮件
    ${already_logged_in}=    Mail Login State Is Valid
    IF    not ${already_logged_in}
        IF   ${QUICKLOGIN}
            Click QuickLogin Button     ${ACCOUNT}
        ELSE
            Click PSword Login Button
            Input AccountAndPassword    ${ACCOUNT}
            Click Login Button
        END
    END

    Open ReciveBox

    Find Mail Of Sender   ${SENDER}  ${SDSUBJECT}  ${SDDATE}

    Screen Shoot Page
    Pause Execution

Get All Draft Mail
    [Documentation]     获取草稿箱里的所有邮件
    ${already_logged_in}=    Mail Login State Is Valid
    IF    not ${already_logged_in}
        IF   ${QUICKLOGIN}
            Click QuickLogin Button     ${ACCOUNT}
        ELSE
            Click PSword Login Button
            Input AccountAndPassword    ${ACCOUNT}
            Click Login Button
        END
    END

    Click Draft Box Button

    @{drafts}=  Get All Drafts
    ${json_text}=    Evaluate    json.dumps($drafts, ensure_ascii=False)    modules=json
    Create File   ${RESULT_FILE}    ${json_text}    encoding=UTF-8

Get Draft Mail Info
    [Documentation]     获取指定草稿的具体信息
    ${already_logged_in}=    Mail Login State Is Valid
    IF    not ${already_logged_in}
        IF   ${QUICKLOGIN}
            Click QuickLogin Button     ${ACCOUNT}
        ELSE
            Click PSword Login Button
            Input AccountAndPassword    ${ACCOUNT}
            Click Login Button
        END
    END

    Click Draft Box Button

    Select Draft Mail By Id     ${DRAFT_ID}

    ${draft_info}=    Read Draft Info
    ${json_text}=    Evaluate    json.dumps($draft_info, ensure_ascii=False)    modules=json
    Create File    ${RESULT_FILE}    ${json_text}    encoding=UTF-8



Send Draft Mail
    [Documentation]     发送草稿箱里的某一个邮件
    ${already_logged_in}=    Mail Login State Is Valid
    IF    not ${already_logged_in}
        IF   ${QUICKLOGIN}
            Click QuickLogin Button     ${ACCOUNT}
        ELSE
            Click PSword Login Button
            Input AccountAndPassword    ${ACCOUNT}
            Click Login Button
        END
    END

    Click Draft Box Button

    Select Draft Mail By Id     ${DRAFT_ID}

    IF  ${SET_CUSTOM_DATE}
        Click Send Setting
        Click Custom Send Time
        Select Correct Time     ${DATE}     ${HOUR}     ${MINUTE}
    END

    Click Send Button

Bind Email
    [Documentation]     绑定邮箱
    Wait User Log In