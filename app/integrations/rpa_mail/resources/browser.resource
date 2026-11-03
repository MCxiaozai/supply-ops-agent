*** Settings ***
Library     Browser
Library     OperatingSystem

*** Variables ***
${LOGIN URL}    https://mail.qq.com/  #邮箱地址
${BROWSER}    chromium  #浏览器内核
${ACCOUNT}
${PROFILE DIR}    ${EMPTY}    #按当前发件账号动态设置浏览器登录资料目录

*** Keywords ***

Open Browser To Mail Page
    [Arguments]     ${account}  ${headless}
    Set Suite Variable   ${ACCOUNT}     ${account}
    ${profile_dir}=    Get Variable Value    \${PROFILE DIR}    ${EMPTY}
    IF    not $profile_dir
        ${profile_root}=    Get Environment Variable    RPA_MAIL_PROFILE_ROOT    data/rpa_mail/browser-profile
        ${profile_dir}=    Set Variable    ${profile_root}${/}${account}
    END
    Set Suite Variable    ${PROFILE DIR}    ${profile_dir}
    New Persistent Context
    ...    userDataDir=${PROFILE DIR}  #数据地址
    ...    browser=${BROWSER}  #浏览器内核
    ...    channel=msedge
    ...    headless=${headless}   #是否不显示浏览器
    ...    url=${LOGIN URL}     #登录页面
