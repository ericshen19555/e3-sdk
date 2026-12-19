# Copyright (c) EM3 Contributors (elvisdragonmao/EM3)
# Copyright (c) 2026 e3-sdk Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# Adapted from EM3 commit bca683c05101d1ab11494aab4adf8e5e6ba99d2d:
#   - src/lib/moodle/types.ts
# Modifications:
#   - Ported TypeScript response interfaces to Python TypedDicts (total=False for null-prone Moodle fields).

from __future__ import annotations

from typing import Any, Literal, TypedDict


class SiteInfo(TypedDict, total=False):
    sitename: str
    username: str
    firstname: str
    lastname: str
    fullname: str
    lang: str
    userid: int
    siteurl: str
    userpictureurl: str
    release: str
    usermaxuploadfilesize: int


class EnrolledCourse(TypedDict, total=False):
    id: int
    shortname: str
    fullname: str
    displayname: str
    summary: str
    summaryformat: int
    category: int
    startdate: int
    enddate: int
    visible: int
    lastaccess: int | None
    isfavourite: bool
    hidden: bool
    format: str
    courseimage: str
    progress: float | None
    completed: bool


class ContentFile(TypedDict, total=False):
    type: Literal["file", "url", "content"]
    filename: str
    filepath: str
    filesize: int
    fileurl: str
    timecreated: int | None
    timemodified: int
    mimetype: str
    sortorder: int
    isexternalfile: bool


class ModuleDate(TypedDict, total=False):
    label: str
    timestamp: int
    dataid: str


class ContentsInfo(TypedDict, total=False):
    filescount: int
    filessize: int
    lastmodified: int
    mimetypes: list[str]
    repositorytype: str


class CourseModule(TypedDict, total=False):
    id: int
    url: str
    name: str
    instance: int
    contextid: int
    description: str
    visible: int
    uservisible: bool
    visibleoncoursepage: int
    modicon: str
    modname: str
    modplural: str
    availabilityinfo: str
    indent: int
    onclick: str
    afterlink: str | None
    customdata: str
    noviewlink: bool
    completion: int
    dates: list[ModuleDate]
    contents: list[ContentFile]
    contentsinfo: ContentsInfo


class CourseSection(TypedDict, total=False):
    id: int
    name: str
    visible: int
    summary: str
    summaryformat: int
    section: int
    hiddenbynumsections: int
    uservisible: bool
    modules: list[CourseModule]


class ForumInfo(TypedDict, total=False):
    id: int
    course: int
    type: str
    name: str
    intro: str
    cmid: int
    numdiscussions: int


class InlineFile(TypedDict, total=False):
    filename: str
    filepath: str
    filesize: int
    fileurl: str
    timemodified: int
    mimetype: str


class ForumDiscussion(TypedDict, total=False):
    id: int
    name: str
    groupid: int
    timemodified: int
    usermodified: int
    timestart: int
    timeend: int
    discussion: int
    parent: int
    userid: int
    created: int
    modified: int
    mailed: int
    subject: str
    message: str
    messageformat: int
    messagetrust: int
    attachment: bool | str
    attachments: list[InlineFile]
    messageinlinefiles: list[InlineFile]
    totalscore: int
    mailnow: int
    userfullname: str
    usermodifiedfullname: str
    userpictureurl: str
    numreplies: int
    numunread: int
    pinned: bool
    locked: bool
    starred: bool


class AssignConfig(TypedDict, total=False):
    plugin: str
    subtype: Literal["assignsubmission", "assignfeedback"]
    name: str
    value: str


class Assignment(TypedDict, total=False):
    id: int
    cmid: int
    course: int
    name: str
    nosubmissions: int
    submissiondrafts: int
    sendnotifications: int
    duedate: int
    allowsubmissionsfromdate: int
    grade: int
    timemodified: int
    completionsubmit: int
    cutoffdate: int
    gradingduedate: int
    teamsubmission: int
    requireallteammemberssubmit: int
    requiresubmissionstatement: int
    maxattempts: int
    attemptreopenmethod: str
    configs: list[AssignConfig]
    intro: str
    introformat: int
    introfiles: list[InlineFile]
    introattachments: list[InlineFile]
    activity: str
    submissionstatement: str
    timelimit: int
    markingworkflow: int
    markingallocation: int
    blindmarking: int


class AssignmentsCourse(TypedDict, total=False):
    id: int
    fullname: str
    shortname: str
    timemodified: int
    assignments: list[Assignment]


class AssignmentsResponse(TypedDict, total=False):
    courses: list[AssignmentsCourse]
    warnings: list[Any]


class SubmissionFileArea(TypedDict, total=False):
    area: str
    files: list[InlineFile]


class SubmissionEditorField(TypedDict, total=False):
    name: str
    description: str
    text: str
    format: int


class SubmissionPlugin(TypedDict, total=False):
    type: str
    name: str
    fileareas: list[SubmissionFileArea]
    editorfields: list[SubmissionEditorField]


class Submission(TypedDict, total=False):
    id: int
    userid: int
    attemptnumber: int
    timecreated: int
    timemodified: int
    timestarted: int | None
    status: Literal["new", "draft", "submitted", "reopened"]
    groupid: int
    assignment: int
    latest: int
    plugins: list[SubmissionPlugin]
    gradingstatus: str


class LastAttempt(TypedDict, total=False):
    submission: Submission
    teamsubmission: Submission
    submissiongroup: int
    submissionsenabled: bool
    locked: bool
    graded: bool
    canedit: bool
    caneditowner: bool
    cansubmit: bool
    extensionduedate: int | None
    timelimit: int
    blindmarking: bool
    gradingstatus: str
    usergroups: list[int]


class FeedbackGrade(TypedDict, total=False):
    grade: str
    timemodified: int
    grader: int


class SubmissionFeedback(TypedDict, total=False):
    grade: FeedbackGrade
    gradefordisplay: str
    gradeddate: int
    plugins: list[SubmissionPlugin]


class AssignmentData(TypedDict, total=False):
    attachments: dict[str, list[InlineFile]]
    activity: str
    activityformat: int


class SubmissionStatus(TypedDict, total=False):
    gradingsummary: Any
    lastattempt: LastAttempt
    feedback: SubmissionFeedback
    previousattempts: list[Any]
    assignmentdata: AssignmentData
    warnings: list[Any]


class CalendarEventIcon(TypedDict, total=False):
    key: str
    component: str
    alttext: str
    iconurl: str


class CalendarEventCourse(TypedDict, total=False):
    id: int
    fullname: str
    shortname: str
    viewurl: str


class CalendarEventAction(TypedDict, total=False):
    name: str
    url: str
    itemcount: int
    actionable: bool
    showitemcount: bool


class CalendarEvent(TypedDict, total=False):
    id: int
    name: str
    description: str
    descriptionformat: int
    location: str
    categoryid: int | None
    groupid: int | None
    userid: int | None
    repeatid: int | None
    eventcount: int | None
    component: str | None
    modulename: str | None
    activityname: str | None
    activitystr: str | None
    instance: int | None
    eventtype: str
    timestart: int
    timeduration: int
    timesort: int
    timeusermidnight: int
    visible: int
    timemodified: int
    overdue: bool
    icon: CalendarEventIcon
    course: CalendarEventCourse
    canedit: bool
    candelete: bool
    url: str
    action: CalendarEventAction
    formattedtime: str
    isactionevent: bool
    iscourseevent: bool
    iscategoryevent: bool
    normalisedeventtype: str
    normalisedeventtypetext: str
    purpose: str


class Notification(TypedDict, total=False):
    id: int
    useridfrom: int
    useridto: int
    subject: str
    shortenedsubject: str
    text: str
    fullmessage: str
    fullmessageformat: int
    fullmessagehtml: str
    smallmessage: str
    contexturl: str | None
    contexturlname: str | None
    timecreated: int
    timecreatedpretty: str
    timeread: int | None
    read: bool
    deleted: bool
    iconurl: str
    component: str
    eventtype: str
    customdata: str
