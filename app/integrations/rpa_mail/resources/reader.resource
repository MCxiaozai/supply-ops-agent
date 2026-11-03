*** Settings ***
Library     Browser
Library    Collections
*** Variables ***
${SENDER}
${SUBJECT}
${DATE}
${SCREENSHOOTDIR}      ${CURDIR}/../runtime/screenshoots

*** Keywords ***

Open ReciveBox
    [Documentation]     点击邮件箱
    Click   css=div.frame-sidebar-menu[data-sidebar-dir-id="1"]

Find Mail Of Sender
    [Documentation]     找到相应邮件并打开
    [Arguments]     ${sender}   ${subject}    ${date}
    Should Not Be Empty   ${sender}
    Should Not Be Empty   ${subject}
    Set Suite Variable   ${SENDER}      ${sender}
    Set Suite Variable   ${SUBJECT}       ${subject}
    Set Suite Variable   ${DATE}        ${date}
    ${sendermail}=      Set Variable
    ...     css=div.mail-list-page-item:has(span.cmp-account-nick:has-text("${sender}")):has(span.mail-subject:has-text("${subject}")):has(div.mail-time:has-text("${date}"))

    Wait For Elements State    ${sendermail}    visible    timeout=5s
    Click   ${sendermail}

Screen Shoot Page
    [Documentation]     页面截图
    Wait For Elements State
    ...     css=div.mail-detail-content[data-a11y="region"]
    ...     visible

    Wait For Email Images Loaded    css=div.mail-detail-content[data-a11y="region"]

    Take Screenshot
    ...     ${SCREENSHOOTDIR}/screenshoot_{index}.png
    ...     fullPage=true

Read Draft Info
    [Documentation]     阅读草稿内容
    ${recipients}=    Read Draft Recipient Field
    ...    css=div.receiver-editor-wrap:has(span:text-is("收件人")) >> div.xmail-cmp-accounts-ellipsis > div.xmail-cmp-account
    ${cc_recipients}=    Read Draft Recipient Field
    ...    css=div.receiver-editor-wrap:has(span:text-is("抄")) >> div.xmail-cmp-accounts-ellipsis > div.xmail-cmp-account
    ${bcc_recipients}=    Read Draft Recipient Field
    ...    css=div.receiver-editor-wrap:has(span:text-is("密")) >> div.xmail-cmp-accounts-ellipsis > div.xmail-cmp-account

    ${subject}=     Get Property   css=input.subject-input    value  #获取主题

    ${body_lines}=    Read Draft Body Lines

    ${draft_info}=    Create Dictionary
    ...    recipients=${recipients}
    ...    cc_recipients=${cc_recipients}
    ...    bcc_recipients=${bcc_recipients}
    ...    subject=${subject}
    ...    body_lines=${body_lines}
    RETURN    ${draft_info}

Read Draft Recipient Field
    [Documentation]    读取一个草稿收件人字段；短暂重试后仍为空则返回空列表
    [Arguments]    ${selector}
    ${recipients}=    Create List
    ${count}=    Get Element Count    ${selector}

    FOR    ${attempt}    IN RANGE    5
        IF    ${count} > 0
            BREAK
        END
        Sleep    200ms
        ${count}=    Get Element Count    ${selector}
    END

    IF    ${count} > 0
        ${recipient_elements}=    Get Elements    ${selector}
        FOR    ${recipient_element}    IN    @{recipient_elements}
            ${recipient}=    Get Text    ${recipient_element} >> span.cmp-account-nick
            Append To List    ${recipients}    ${recipient}
        END
    END
    RETURN    ${recipients}

Read Draft Body Lines
    [Documentation]    按页面顺序读取草稿正文的每一行及其中的链接和图片
    ${editor}=    Set Variable    css=div.xmail-cmp-editor-content[contenteditable="true"]
    Wait For Elements State    ${editor}    visible    timeout=10s

    ${body_lines}=    Evaluate JavaScript
    ...    ${editor}
    ...    (editor) => {
    ...        const lines = Array.from(editor.children);
    ...        return lines.map((line, index) => {
    ...            const links = Array.from(line.querySelectorAll('a[href]')).map((link) => ({
    ...                text: link.innerText,
    ...                url: link.getAttribute('href')
    ...            }));
    ...            const images = Array.from(line.querySelectorAll('img')).map((image) => ({
    ...                src: image.getAttribute('src'),
    ...                alt: image.alt
    ...            }));
    ...            return {
    ...                line: index + 1,
    ...                text: line.innerText,
    ...                links: links,
    ...                images: images
    ...            };
    ...        });
    ...    }

    RETURN    ${body_lines}

Get All Drafts
    [Documentation]     获取所有草稿邮件
    ${mail_items}=  Get Elements
    ...     css=div.ui-float-scroll-body > div.mail-list-page-item[data-a11y="listitem"][data-mailid]:visible

    ${drafts}=  Create List

    FOR    ${item}    IN    @{mail_items}
        ${recipient_elements}=    Get Elements    ${item} >> span.cmp-account-nick  #获取每个邮件下的收件人列表
        ${recipients}=    Create List

        FOR    ${recipient_element}    IN    @{recipient_elements}
            ${recipient}=    Get Text    ${recipient_element}
            Append To List    ${recipients}    ${recipient}
        END

        ${subject}=     Get Text   ${item} >> span.mail-subject  #页面会为无主题草稿显示默认文案
        ${saved_at}=     Get Text   ${item} >> div.mail-time  #获取存储时间
        ${draft_id}=    Get Attribute    ${item}    data-mailid     #获取该邮件的id

        ${draft}=    Create Dictionary  #将信息组合
        ...    draft_id=${draft_id}
        ...    subject=${subject}
        ...    recipients=${recipients}
        ...    saved_at=${saved_at}
        Append To List    ${drafts}    ${draft}
    END

    RETURN  ${drafts}

Select Draft Mail By Id
    [Documentation]     根据Id去点开对应的草稿
    [Arguments]     ${draft_id}
    Should Not Be Empty   ${draft_id}
    ${locator}=    Set Variable    css=div.mail-list-page-item[data-mailid="${draft_id}"]
    Wait For Elements State    ${locator}    visible    timeout=10s
    Click    ${locator}

Wait For Email Images Loaded
    [Documentation]    等待邮件正文中的所有图片成功加载
    [Arguments]    ${container_selector}

    Wait For Elements State
    ...    ${container_selector}
    ...    visible
    ...    timeout=15s

    Wait For Function
    ...    (container) => Array.from(container.querySelectorAll('img')).every((img) => img.complete && img.naturalWidth > 0)
    ...    selector=${container_selector}
    ...    polling=200ms
    ...    timeout=15s
    ...    message=邮件正文中的图片未在规定时间内加载完成

Click Draft Box Button
    [Documentation]     点击草稿箱
    Click   css=div.sidebar-menu-text:text-is("草稿箱")

    Wait For Elements State     #等待页面切换完成
    ...    css=span.toolbar-folder-name:text-is("草稿箱")
    ...    visible
    ...    timeout=10s
