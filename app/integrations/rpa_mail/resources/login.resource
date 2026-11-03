*** Settings ***
Library     Browser

*** Variables ***
${QQ LOGIN FRAME}  iframe[title="QQ登录"] >>> iframe[id=ptlogin_iframe]  #邮箱组件
${COMPOSE BUTTON}  css=div.frame-sidebar-compose-btn[data-a11y="button"]

*** Keywords ***

Click PSword Login Button  #点击密码登录按钮
    Click   ${QQ LOGIN FRAME} >>> id=switcher_plogin

Input AccountAndPassword  #输入账户及密码
    [Arguments]     ${account}
    Wait For Elements State  #等待输入框加载
    ...     ${QQ LOGIN FRAME} >>> id=u
    ...     visible
    ...     timeout=5s

    Fill Text  #填写账户
    ...     ${QQ LOGIN FRAME} >>> id=u
    ...     ${account}

    # Type Secret 从环境变量读取密码，Robot 日志只显示变量名，不记录密码值。
    Type Secret
    ...     ${QQ LOGIN FRAME} >>> id=p
    ...     %RPA_MAIL_PASSWORDS

Click Login Button  #点击确认登录按钮
    Click   ${QQ LOGIN FRAME} >>> id=login_button

Click QuickLogin Button  #点击快捷登录按钮
    [Arguments]     ${account}
    Click   ${QQ LOGIN FRAME} >>> css=a.face[uin="${account}"]

Resolve Mail Login State
    [Documentation]    判断当前邮箱页面是已登录还是需要登录

    # 优先检查邮箱主页，防止页面跳转过程中误判。
    ${compose_count}=    Get Element Count
    ...    ${COMPOSE BUTTON}

    IF    ${compose_count} > 0
        RETURN    ${True}
    END

    # 邮箱主页不存在时，再检查登录组件。
    ${login_count}=    Get Element Count
    ...    ${QQ LOGIN FRAME}

    IF    ${login_count} > 0
        ${login_states}=    Get Element States
        ...    ${QQ LOGIN FRAME}

        IF    'visible' in $login_states
            RETURN    ${False}
        END
    END

    # 两种页面都没有出现，说明页面仍在加载，让外层继续重试。
    Fail    邮箱页面状态尚未确定

Mail Login State Is Valid  #判断当前是否已经成功登录
    [Documentation]     最多等待5秒，每100毫秒检查一次页面状态
    ${logged_in}=    Wait Until Keyword Succeeds
    ...    5s
    ...    100ms
    ...    Resolve Mail Login State

    RETURN    ${logged_in}

Resolve Mail Login State And Require Login
    [Documentation]     如果未登录则报错，进而使外部循环重试
    ${logged_in}=    Resolve Mail Login State
    Should Be True    ${logged_in}    msg=用户尚未登录
    RETURN    ${logged_in}

Wait User Log In
    [Documentation]     等待用户登录
    ${logged_in}=   Wait Until Keyword Succeeds  #如果出错则重试
    ...     120s
    ...     500ms
    ...     Resolve Mail Login State And Require Login
    RETURN  ${logged_in}

